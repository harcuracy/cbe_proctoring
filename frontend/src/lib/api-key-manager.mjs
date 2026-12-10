// Secrets live only in the open dialog. No storage, telemetry or automatic retries.
export const KEY_PROFILES = Object.freeze({
  platform: ['exams:generate', 'exams:read', 'attempts:issue', 'attempts:read', 'results:read',
    'grades:write', 'curriculum:read', 'curriculum:write', 'knowledge:read', 'knowledge:write',
    'policy:read', 'policy:write', 'sessions:read', 'sessions:write', 'evidence:read', 'reviews:write'],
  reporting: ['results:read'],
  grader: ['exams:read', 'attempts:read', 'grades:write', 'results:read'],
  custom: [],
});

export function canGrant(grants, permissions) {
  return grants.includes('*') || permissions.every(permission => grants.includes(permission));
}

export function keyExpiry(value, date, now = new Date()) {
  if (value === 'never') return null;
  const expiry = value === 'custom' ? new Date(`${date}T23:59:59`) : new Date(now.getTime() + Number(value) * 86400000);
  if (!Number.isFinite(expiry.getTime()) || expiry <= now || !['custom', '30', '90', '365'].includes(value)) {
    throw new Error('Choose an expiry date in the future.');
  }
  return expiry.toISOString();
}

export function keyActionAllowed(key, grants, action, now = new Date()) {
  if (!canGrant(grants, key.permissions) || key.status === 'revoked') return false;
  if (action === 'revoke') return true;
  return key.status === 'active' && !key.rotated_to_id && (!key.expires_at || new Date(key.expires_at) > now);
}

export function createKeyManager({request, isAdmin, onCredentialRetired, document: doc = document}) {
  const $ = id => doc.getElementById(id);
  const dialogs = ['api-key-create-dialog', 'api-key-action-dialog', 'api-key-secret-dialog'];
  let revision = 0, catalog = null, offset = 0, page = null, busy = false, visible = false;
  let action = null, retireOnClose = false;
  const current = token => token === revision && visible && isAdmin();
  const dateLabel = value => value ? new Date(value).toLocaleDateString(undefined, {year: 'numeric', month: 'short', day: 'numeric'}) : 'No expiry';
  const node = (tag, text, className) => {
    const element = doc.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  function controls() {
    const enabled = visible && isAdmin() && !!catalog && !busy;
    $('api-key-new').disabled = !enabled;
    $('api-keys-refresh').disabled = !visible || !isAdmin() || busy;
    $('api-keys-previous').disabled = !enabled || offset === 0;
    $('api-keys-next').disabled = !enabled || !page?.has_more;
    doc.querySelectorAll('#api-keys-rows button').forEach(button => { button.disabled = !enabled || button.dataset.allowed !== 'true'; });
    doc.querySelectorAll('.api-key-dialog button, .api-key-dialog input, .api-key-dialog select').forEach(element => {
      element.disabled = busy || element.dataset.forbidden === 'true';
    });
  }
  function eraseSecret() {
    $('api-key-secret').value = '';
    $('api-key-copy-status').textContent = '';
    $('api-key-secret-expiry').textContent = '';
    if (retireOnClose) {
      retireOnClose = false;
      onCredentialRetired('Your current key was rotated. Sign in with the replacement key.');
    }
  }
  function clear() {
    revision++;
    visible = false;
    catalog = null; page = null; offset = 0; action = null; busy = false;
    // Credential changes must not cause another sign-out while clearing.
    retireOnClose = false;
    for (const id of dialogs) if ($(id).open) $(id).close();
    eraseSecret();
    $('api-key-create-form').reset();
    $('api-key-permissions').replaceChildren();
    $('api-key-action-description').textContent = '';
    $('api-keys-rows').replaceChildren();
    $('api-keys-page').textContent = '';
    $('api-keys-empty').hidden = true;
    $('api-keys-status').textContent = 'Sign in with a key-management credential to continue.';
    controls();
  }
  function hide() {
    const retired = retireOnClose;
    clear();
    if (retired) onCredentialRetired('Your current key was rotated. Sign in with the replacement key.');
  }
  function render() {
    $('api-keys-rows').replaceChildren();
    for (const key of page.items) {
      const row = node('tr');
      const name = node('td');
      name.append(node('strong', key.name), node('small', key.key_id));
      const permissions = node('td');
      const details = node('details');
      details.append(node('summary', key.permissions.includes('*') ? 'All permissions' : `${key.permissions.length} permissions`));
      const list = node('ul');
      key.permissions.forEach(permission => list.append(node('li', permission)));
      details.append(list); permissions.append(details);
      const status = node('td'); status.append(node('span', key.status, `api-key-state ${key.status}`));
      const actions = node('td'), group = node('div', undefined, 'button-row');
      for (const verb of ['rotate', 'revoke']) {
        const button = node('button', verb === 'rotate' ? 'Rotate' : 'Revoke', 'quiet');
        button.type = 'button';
        button.setAttribute('aria-label', `${button.textContent} ${key.name}`);
        button.dataset.allowed = String(keyActionAllowed(key, catalog.caller.permissions, verb));
        button.addEventListener('click', () => openAction(key, verb)); group.append(button);
      }
      actions.append(group);
      row.append(name, permissions, status, node('td', dateLabel(key.created_at)), node('td', dateLabel(key.expires_at)), actions);
      $('api-keys-rows').append(row);
    }
    $('api-keys-empty').hidden = page.items.length !== 0;
    $('api-keys-page').textContent = page.items.length ? `Showing ${offset + 1}–${offset + page.items.length}` : '';
  }
  async function load(nextOffset = offset) {
    if (busy) return;
    visible = true;
    if (!isAdmin()) { controls(); return; }
    const token = ++revision;
    busy = true; controls();
    $('api-keys-status').textContent = 'Loading keys…';
    try {
      const [permissions, listing] = await Promise.all([
        request('/api-keys/permissions'), request(`/api-keys?limit=20&offset=${nextOffset}`),
      ]);
      if (!current(token)) return;
      catalog = permissions.data; page = listing.data; offset = page.offset;
      render(); $('api-keys-status').textContent = '';
    } catch (error) {
      if (!current(token)) return;
      catalog = null; page = null; $('api-keys-rows').replaceChildren();
      $('api-keys-empty').hidden = true; $('api-keys-page').textContent = '';
      $('api-keys-status').textContent = error.status === 403 ? 'This page requires keys:manage permission.' : error.message;
    } finally { if (current(token)) { busy = false; controls(); } }
  }
  function selectedPermissions() {
    return [...doc.querySelectorAll('#api-key-permissions input:checked')].map(input => input.value);
  }
  function updatePermissionSummary() {
    $('api-key-permission-summary').textContent = `Permissions (${selectedPermissions().length} selected)`;
  }
  function applyProfile() {
    const profile = KEY_PROFILES[$('api-key-profile').value];
    doc.querySelectorAll('#api-key-permissions input').forEach(input => { input.checked = !input.disabled && profile.includes(input.value); });
    updatePermissionSummary();
  }
  function openCreate() {
    if (busy || !catalog || !isAdmin()) return;
    $('api-key-create-form').reset(); $('api-key-date-label').hidden = true;
    $('api-key-date').required = false;
    $('api-key-create-status').textContent = '';
    $('api-key-permissions').replaceChildren();
    for (const item of catalog.items) {
      const label = node('label'), input = doc.createElement('input');
      input.type = 'checkbox'; input.value = item.permission;
      input.dataset.forbidden = String(!canGrant(catalog.caller.permissions, [item.permission]));
      input.disabled = input.dataset.forbidden === 'true';
      label.title = item.description;
      label.append(input, node('span', item.permission));
      input.addEventListener('change', () => { $('api-key-profile').value = 'custom'; updatePermissionSummary(); });
      $('api-key-permissions').append(label);
    }
    for (const option of $('api-key-profile').options) option.disabled = !canGrant(catalog.caller.permissions, KEY_PROFILES[option.value]);
    if ($('api-key-profile').selectedOptions[0].disabled) $('api-key-profile').value = 'custom';
    $('api-key-permissions').parentElement.open = $('api-key-profile').value === 'custom';
    applyProfile(); $('api-key-create-dialog').showModal();
  }
  function openAction(key, verb) {
    if (busy || !catalog || !isAdmin() || !keyActionAllowed(key, catalog.caller.permissions, verb)) return;
    action = {key, verb};
    $('api-key-action-title').textContent = verb === 'rotate' ? 'Rotate API key' : 'Revoke API key';
    $('api-key-action-submit').textContent = verb === 'rotate' ? 'Rotate key' : 'Revoke key';
    $('api-key-action-description').textContent = verb === 'rotate'
      ? `Create a replacement for “${key.name}” with the same permissions.`
      : `“${key.name}” will stop working. Issued exam tokens remain valid.`;
    $('api-key-overlap-label').hidden = verb !== 'rotate';
    $('api-key-overlap').value = '300';
    $('api-key-action-status').textContent = '';
    $('api-key-action-dialog').showModal();
  }
  function showSecret(data, selfRotation) {
    retireOnClose = selfRotation;
    $('api-key-secret').value = data.api_key;
    $('api-key-secret-expiry').textContent = data.key.expires_at ? `Expires ${dateLabel(data.key.expires_at)}.` : 'No expiry.';
    $('api-key-copy-status').textContent = '';
    $('api-key-secret-dialog').showModal();
  }
  async function mutate(kind) {
    if (busy || !catalog || !isAdmin()) return;
    const token = revision;
    const status = $(kind === 'create' ? 'api-key-create-status' : 'api-key-action-status');
    let path = '/api-keys', body, selfRotation = false, selfRevoke = false;
    try {
      if (kind === 'create') {
        const permissions = selectedPermissions();
        if (!permissions.length) throw new Error('Select at least one permission.');
        const name = $('api-key-name').value.trim();
        if (!name) throw new Error('Enter a name for this key.');
        body = {name, permissions, expires_at: keyExpiry($('api-key-expiry').value, $('api-key-date').value)};
      } else {
        const {key, verb} = action;
        path += `/${encodeURIComponent(key.key_id)}/${verb}`;
        body = {expected_version: key.version};
        if (verb === 'rotate') body.overlap_seconds = Number($('api-key-overlap').value);
        selfRotation = verb === 'rotate' && key.key_id === catalog.caller.key_id;
        selfRevoke = verb === 'revoke' && key.key_id === catalog.caller.key_id;
      }
    } catch (error) { status.textContent = error.message; return; }
    busy = true; controls(); status.textContent = 'Saving…';
    let succeeded = false;
    try {
      const {data} = await request(path, {method: 'POST', body});
      if (!current(token)) return;
      succeeded = true; status.textContent = '';
      $(kind === 'create' ? 'api-key-create-dialog' : 'api-key-action-dialog').close();
      if (selfRevoke) { onCredentialRetired('Your current key was revoked. Sign in with another administrator key.'); return; }
      if (data.api_key) showSecret(data, selfRotation);
    } catch (error) {
      if (!current(token)) return;
      status.textContent = error.status === 409 ? 'This key changed. Close this dialog and refresh before retrying.'
        : error.status ? error.message : 'The result could not be confirmed. Close this dialog and refresh the list before trying again.';
    } finally {
      if (current(token)) {
        busy = false; controls();
        // Never refresh with a retired credential before its replacement is copied.
        if (succeeded && !selfRotation) void load(kind === 'create' ? 0 : offset);
      }
    }
  }
  $('api-keys-refresh').addEventListener('click', () => load());
  $('api-keys-previous').addEventListener('click', () => load(Math.max(0, offset - 20)));
  $('api-keys-next').addEventListener('click', () => load(offset + 20));
  $('api-key-new').addEventListener('click', openCreate);
  $('api-key-profile').addEventListener('change', applyProfile);
  $('api-key-expiry').addEventListener('change', () => {
    const custom = $('api-key-expiry').value === 'custom';
    $('api-key-date-label').hidden = !custom; $('api-key-date').required = custom;
  });
  $('api-key-create-form').addEventListener('submit', event => { event.preventDefault(); void mutate('create'); });
  $('api-key-action-form').addEventListener('submit', event => { event.preventDefault(); void mutate('action'); });
  doc.querySelectorAll('[data-key-close]').forEach(button => button.addEventListener('click', () => { if (!busy) $(button.dataset.keyClose).close(); }));
  for (const id of dialogs) $(id).addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  $('api-key-secret-dialog').addEventListener('close', eraseSecret);
  $('api-key-secret-done').addEventListener('click', () => { if (!busy) $('api-key-secret-dialog').close(); });
  $('api-key-copy').addEventListener('click', async () => {
    const token = revision;
    try {
      await navigator.clipboard.writeText($('api-key-secret').value);
      if (current(token) && $('api-key-secret-dialog').open) $('api-key-copy-status').textContent = 'Copied.';
    } catch {
      if (current(token) && $('api-key-secret-dialog').open) {
        $('api-key-secret').focus(); $('api-key-secret').select();
        $('api-key-copy-status').textContent = 'Select and copy the key manually.';
      }
    }
  });
  doc.defaultView?.addEventListener('pagehide', hide);
  return {load, hide, clear};
}

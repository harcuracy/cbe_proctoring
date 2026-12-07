import test from 'node:test';
import assert from 'node:assert/strict';
import {decryptExamDraft, encryptExamDraft} from '../src/lib/api-client.mjs';

const key = 'synthetic-workspace-key-used-only-by-tests';
const draft = {candidate_id: 'test-learner', exam: {title: 'Private course exam α',
  questions: [{question: '<script>never run</script>', starter_code: '  # keep spaces\n\n'}]},
  answer_key: [{reference_solution: 'print("secret solution")\n', private_tests: [{input: '  a\n', expected_output: 'b  \n'}]}]};

test('draft encryption preserves private fields, Unicode and whitespace without plaintext metadata', async () => {
  const encrypted = await encryptExamDraft(draft, key);
  for (const value of ['test-learner', 'Private course', 'secret solution', key]) assert.ok(!encrypted.includes(value));
  assert.deepEqual(await decryptExamDraft(encrypted, ` ${key} `), draft);
  assert.notEqual(await encryptExamDraft(draft, key), encrypted);
});

test('wrong keys and changed ciphertext cannot open a draft', async () => {
  const encrypted = await encryptExamDraft(draft, key);
  await assert.rejects(decryptExamDraft(encrypted, 'another-workspace-key'), /same admin key/);
  const changed = JSON.parse(encrypted);
  const bytes = Buffer.from(changed.ciphertext, 'base64');
  bytes[0] ^= 1;
  changed.ciphertext = bytes.toString('base64');
  await assert.rejects(decryptExamDraft(JSON.stringify(changed), key), /unchanged file/);
});

test('unsupported, oversized and malformed drafts fail before use', async () => {
  for (const file of ['{', 'null', '{}', JSON.stringify({...JSON.parse(await encryptExamDraft(draft, key)), version: 9})]) {
    await assert.rejects(decryptExamDraft(file, key));
  }
  const malformed = JSON.parse(await encryptExamDraft(draft, key));
  malformed.iv = 'not base64';
  await assert.rejects(decryptExamDraft(JSON.stringify(malformed), key), /Invalid private draft/);
  await assert.rejects(decryptExamDraft('x'.repeat(1024 * 1024 + 1), key), /under 1 MB/);
  await assert.rejects(encryptExamDraft({data: 'x'.repeat(512 * 1024)}, key), /512 KB/);
  await assert.rejects(encryptExamDraft(draft, ' '), /admin key/);
});

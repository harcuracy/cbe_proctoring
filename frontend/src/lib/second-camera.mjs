import QRCode from 'qrcode';

export async function gatherIce(peer, timeout = 4000) {
  if (peer.iceGatheringState === 'complete') return;
  await new Promise(resolve => {
    let timer;
    const finish = () => { clearTimeout(timer); peer.removeEventListener('icegatheringstatechange', changed); resolve(); };
    const changed = () => { if (peer.iceGatheringState === 'complete') finish(); };
    peer.addEventListener('icegatheringstatechange', changed);
    timer = setTimeout(finish, timeout);
  });
}

export class DeskCamera {
  constructor({request, path, clientId, canvas, video, image, status, confirmButton, fetchImage, onChange}) {
    Object.assign(this, {request, path, clientId, canvas, video, image, status, confirmButton, fetchImage, onChange});
    this.closed = false; this.current = null; this.seenOffer = null; this.lastImage = null; this.peer = null;
  }
  get ready() { return !this.closed && Boolean(this.current?.connected) && performance.now() - this.receivedAt < 7000; }
  async start() { this.closed = false; await this.poll(); }
  async pair() {
    const {data} = await this.request(this.path('/second-camera/pair'), {method: 'POST', body: {client_id: this.clientId}});
    this.resetPeer(); this.current = data; this.lastImage = null;
    this.canvas.hidden = false;
    await QRCode.toCanvas(this.canvas, new URL(data.camera_path, location.origin).href, {width: 240, margin: 4, errorCorrectionLevel: 'M'});
    await this.poll();
  }
  async confirm() {
    const {data} = await this.request(this.path('/second-camera/confirm'), {method: 'POST', body: {client_id: this.clientId}});
    this.current = data; this.receivedAt = performance.now(); this.onChange();
    await this.poll();
  }
  resetPeer() {
    this.peer?.close(); this.peer = null; this.seenOffer = null; this.previewReady = false;
    this.video.srcObject = null; this.video.hidden = true; this.image.hidden = true;
  }
  async negotiate(data) {
    if (!data.offer || !globalThis.RTCPeerConnection || this.seenOffer === data.offer.sdp) return;
    this.peer?.close(); this.seenOffer = data.offer.sdp;
    const peer = new RTCPeerConnection({iceServers: data.ice_servers}); this.peer = peer;
    peer.ontrack = event => {
      if (this.closed || this.peer !== peer) return;
      this.video.srcObject = event.streams[0] || new MediaStream([event.track]);
      void this.video.play().catch(() => {});
    };
    await peer.setRemoteDescription(data.offer);
    await peer.setLocalDescription(await peer.createAnswer());
    await gatherIce(peer);
    if (!this.closed && this.peer === peer) await this.request(this.path('/second-camera/answer'), {method: 'POST', body: peer.localDescription.toJSON()});
  }
  async poll() {
    clearTimeout(this.timer);
    if (this.closed || this.polling) return;
    this.polling = true;
    try {
      const {data} = await this.request(this.path('/second-camera'));
      if (this.closed) return;
      if (this.current?.pair_id !== data.pair_id) { this.resetPeer(); this.lastImage = null; }
      this.current = data; this.receivedAt = performance.now();
      if (data.status === 'ended') { this.stop(); return; }
      if (data.last_frame_at && this.lastImage !== data.last_frame_at) {
        try {
          const blob = await this.fetchImage();
          if (!this.closed) {
            if (this.imageUrl) URL.revokeObjectURL(this.imageUrl);
            this.imageUrl = URL.createObjectURL(blob); this.image.src = this.imageUrl;
            this.lastImage = data.last_frame_at; this.previewReady = true;
          }
        } catch { /* Retry the snapshot without blocking pairing or reconnects. */ }
      }
      void this.negotiate(data).catch(() => { /* A fresh snapshot remains available if direct video fails. */ });
      const videoLive = this.peer?.connectionState === 'connected' && this.video.readyState >= 2;
      this.video.hidden = !videoLive; this.image.hidden = videoLive || !this.previewReady;
      this.canvas.hidden = Boolean(data.confirmed && data.connected);
      this.confirmButton.disabled = data.status !== 'connected' || !this.previewReady || data.confirmed;
      this.confirmButton.textContent = data.confirmed ? 'Desk view confirmed' : 'Confirm desk camera view';
      this.status.textContent = data.status === 'connected'
        ? `${data.confirmed ? 'Phone camera connected.' : 'Check the picture, then confirm the desk camera view.'} ${videoLive ? 'Live video.' : 'Photo preview updates every five seconds.'}`
        : data.status === 'paired' ? 'Phone paired. Allow camera access and keep its page open.'
        : data.status === 'expired' ? 'The code expired. Generate a new QR code.'
        : 'Scan the QR code with your phone, then allow camera access.';
      this.onChange();
    } catch (error) {
      this.current = null; this.confirmButton.disabled = true;
      this.status.textContent = `Phone camera unavailable: ${error.message}`; this.onChange();
    } finally {
      this.polling = false;
      if (!this.closed) this.timer = setTimeout(() => void this.poll(), 2000);
    }
  }
  stop() {
    this.closed = true; clearTimeout(this.timer); this.resetPeer();
    if (this.imageUrl) URL.revokeObjectURL(this.imageUrl);
    this.imageUrl = null; this.image.removeAttribute('src');
    this.canvas.hidden = true; this.onChange();
  }
}

// Start from the repository root. Backend settings stay in backend/.env.
import {spawn} from 'node:child_process';
import {existsSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('..', import.meta.url));
const backendDir = path.join(root, 'backend');
const python = path.join(backendDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
if (!existsSync(python)) {
  console.error('Create backend/.venv and install the backend requirements first. See README.md.');
  process.exit(1);
}

const backend = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000', '--ws-max-size', '1024'], {
  cwd: backendDir,
  stdio: 'inherit',
  windowsHide: true,
});
let frontend;
let stopping = false;
async function stop(code) {
  if (stopping) return;
  stopping = true;
  if (backend.exitCode === null) backend.kill();
  await frontend?.close();
  process.exitCode = code;
}
backend.on('error', (error) => { console.error(error.message); void stop(1); });
backend.on('exit', (code) => { void stop(code ?? 1); });
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => { void stop(0); });

if (!process.argv.includes('--backend-only')) {
  try {
    const {createServer} = await import('vite');
    frontend = await createServer({configFile: path.join(root, 'frontend/vite.config.js'), root: path.join(root, 'frontend')});
    await frontend.listen();
    frontend.printUrls();
  } catch (error) {
    console.error(`Could not start frontend: ${error.message}`);
    await stop(1);
  }
}

// Renders launch.html frame by frame through headless Chrome (DevTools protocol) and pipes it to ffmpeg.
//   node render.mjs shot <seconds> <out.png>        one still frame
//   node render.mjs video <out.mp4> [fps]           whole video (silent audio track)
import { spawn } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const PORT = 9400 + Math.floor(Math.random() * 400);
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${PORT}`,
  `--user-data-dir=${mkdtempSync(join(tmpdir(), 'kaspi-launch-'))}`, '--hide-scrollbars',
  '--force-device-scale-factor=1', '--window-size=1280,720', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));

let wsUrl;
for (let i = 0; i < 60 && !wsUrl; i++) {
  try { wsUrl = (await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json()).find(t => t.type === 'page')?.webSocketDebuggerUrl; }
  catch { await sleep(250); }
}
const ws = new WebSocket(wsUrl);
await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map();
ws.addEventListener('message', e => { const m = JSON.parse(e.data); if (pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
const send = (method, params = {}) => new Promise((res, rej) => {
  const i = ++id; pending.set(i, m => (m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result)));
  ws.send(JSON.stringify({ id: i, method, params }));
});
const finish = async (code = 0) => { try { await send('Browser.close'); } catch {} chrome.kill(); process.exit(code); };

await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 720, deviceScaleFactor: 2, mobile: false });
await send('Page.navigate', { url: pathToFileURL(join(here, 'launch2.html')).href });
await sleep(1500);
const total = (await send('Runtime.evaluate', { expression: 'TOTAL', returnByValue: true })).result.value;

if (process.argv[2] === 'shot') {
  await send('Runtime.evaluate', { expression: `render(${parseFloat(process.argv[3])});document.querySelectorAll('.world').forEach(w=>w.style.transform='none');document.querySelectorAll('.cur').forEach(c=>c.style.display='none')` });
  const { data } = await send('Page.captureScreenshot', { format: 'png', clip: { x: 600, y: 26, width: 612, height: 668, scale: 1 } });
  writeFileSync(process.argv[4], Buffer.from(data, 'base64'));
  console.log('total', total);
  await finish();
} else {
  const out = process.argv[3], fps = parseInt(process.argv[4] || '30');
  const ff = spawn('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'image2pipe', '-framerate', String(fps), '-c:v', 'mjpeg', '-i', '-',
    '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-shortest',
    '-vf', 'format=yuv420p', '-c:v', 'libx264', '-preset', 'medium', '-crf', '17', '-c:a', 'aac', '-b:a', '128k',
    '-movflags', '+faststart', out], { stdio: ['pipe', 'inherit', 'inherit'] });
  const n = Math.round(total * fps), t0 = Date.now();
  for (let f = 0; f < n; f++) {
    await send('Runtime.evaluate', { expression: `render(${f / fps})` });
    const { data } = await send('Page.captureScreenshot', { format: 'jpeg', quality: 94 });
    if (!ff.stdin.write(Buffer.from(data, 'base64'))) await new Promise(r => ff.stdin.once('drain', r));
    if (f % 300 === 0) console.log(`frame ${f}/${n}  ${((Date.now() - t0) / 1000).toFixed(0)}s`);
  }
  ff.stdin.end(); await new Promise(r => ff.on('close', r));
  console.log('done', out, 'duration', total);
  await finish();
}

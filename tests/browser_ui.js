// Real Control Center + Chromium: CSP, unsaved forms, brand palette, status dashboard, keyboard access and responsive tabs.
// VICTOR_SHOTS_DIR=dir saves per-tab screenshots at 1366 and 390 px.
// npm install --no-save playwright; npx playwright install chromium; node tests/browser_ui.js
// PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH selects an already installed Chromium.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {spawn} = require('node:child_process');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const root = path.resolve(__dirname, '..', 'airootfs/usr/local');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'victorui-'));
const env = {...process.env, HOME: tmp, XDG_CACHE_HOME: tmp + '/cache',
  VICTOR_DATA: tmp + '/data', VICTOR_RUN_DIR: tmp + '/run', VICTOR_CC_PORT: '18788',
   VICTOR_FLEET_DIR: tmp + '/fleet', VICTOR_FLEET_BIN: path.resolve(__dirname, '..', 'fleet/bin/victor-fleet'), VICTOR_FLEET_LIB: path.resolve(__dirname, '..', 'fleet')};
fs.mkdirSync(tmp + '/data/models', {recursive: true});
fs.mkdirSync(tmp + '/notes', {recursive: true});
fs.writeFileSync(tmp + '/notes/lease.md', '# Lease\n\nPets: one cat is allowed with a deposit of 300 dollars.\n');
fs.writeFileSync(tmp + '/notes/recipe.txt', 'Bread needs flour, water, salt and yeast.');


// Smallest valid GGUF v3 (no tensors, no metadata) so the model library has a real file to hash.
const ggufHeader = Buffer.alloc(24); ggufHeader.write('GGUF', 0); ggufHeader.writeUInt32LE(3, 4);
fs.writeFileSync(tmp + '/data/models/tiny-Q4_K_M.gguf', Buffer.concat([ggufHeader, Buffer.alloc(64 * 1024)]));
const cc = spawn('python3', ['-I', root + '/lib/victorlinux/control_center.py'], {env});
let output = '';
cc.stdout.on('data', b => { output += b; });
cc.stderr.on('data', b => { output += b; });
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
 let browser;
 try {
  const tokenFile = tmp + '/cache/victorlinux/cc.token';
  for (let i = 0; i < 100 && !fs.existsSync(tokenFile) && cc.exitCode === null; i++) await sleep(100);
  assert.ok(fs.existsSync(tokenFile), 'Server startup failed: ' + output);
  const token = fs.readFileSync(tokenFile, 'utf8').trim();
  browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined, args: JSON.parse(process.env.PLAYWRIGHT_CHROMIUM_ARGS || "[]")});
  const page = await browser.newPage({colorScheme: 'light', viewport: {width: 1366, height: 900}});
  const errors = [], foreign = [];
  page.on('pageerror', e => errors.push(e.message));
  // No external fonts, CDNs or network calls: every request stays on the local Control Center origin.
  page.on('request', r => { if (!/^(http:\/\/127\.0\.0\.1:18788\/|data:|blob:)/.test(r.url())) foreign.push(r.url()); });
  // The source checkout has no root helper installed: fixture this one read-only response.
  await page.route('**/api/storage', route => route.fulfill({json: {
   state: {mode: 'missing', message: 'No persistent storage selected.'}, partitions: [],
  }}));
  await page.goto('http://127.0.0.1:18788/#t=' + token);
  await page.waitForFunction(() => !['storage…', 'storage...'].includes(document.querySelector('#storagePill').textContent));
  assert.equal(await page.locator('#nav button').count(), await page.locator('main section').count());
  assert.ok(await page.locator('#nav button').count() >= 7);
  const csp = (await page.request.get('http://127.0.0.1:18788/')).headers()['content-security-policy'];
  assert.match(csp, /script-src[^;]*nonce-/);
  assert.doesNotMatch(csp, /script-src[^;]*unsafe-inline/);
  console.log('PASS real server, authenticated status, CSP nonce');
  // Fleet tab: start / pair / stop the real coordinator through the UI
  await page.locator('[data-t="fleet"]').click();
  await page.waitForFunction(() => /Fleet off/i.test(document.getElementById('fOut').textContent) && /stopped/i.test(document.getElementById('fOut').textContent));
  assert.match(await page.locator('#t-fleet').innerText(), /Linux compute workers/);
  assert.match(await page.locator('#t-fleet').innerText(), /Android devices/);
  assert.match(await page.locator('#t-fleet').innerText(), /Network-only/);
  await page.click('#fStart');
  await page.waitForFunction(() => /running on 127\.0\.0\.1/.test(document.getElementById('fOut').textContent), null, {timeout: 15000});
  await page.click('#fPair');
  await page.waitForFunction(() => /Pairing secret/.test(document.getElementById('fOut').textContent) && /[0-9a-f]{64}/.test(document.getElementById('fOut').textContent));
  await page.click('#fStop'); await sleep(1500); await page.click('#fRef');
  await page.waitForFunction(() => /Fleet off/i.test(document.getElementById('fOut').textContent) && /stopped/i.test(document.getElementById('fOut').textContent));
  console.log('PASS fleet tab start/pair/stop');
  // PC fleet: offline peer cannot launch commands; fixture network metadata only.
  await page.route('**/api/pc-nodes', route => {
   if (route.request().method() === 'GET') return route.fulfill({json:{connected:true,nodes:[
    {name:'USB test PC',os:'linux',online:true,ips:['100.64.0.2'],target:'100.64.0.2'},
    {name:'Offline test PC',os:'linux',online:false,ips:['100.64.0.3'],target:null}]}});
   const data=route.request().postDataJSON();
   assert.equal(data.action,'hardware'); assert.equal(data.ip,'100.64.0.2');
   return route.fulfill({json:{source:'remote_self_report',hardware:{architecture:'x86_64'}}});
  });
  await page.click('#pcNodesRefresh');
  await page.waitForFunction(() => document.querySelector('#pcNodesList').textContent.includes('USB test PC'));
  assert.match(await page.locator('#pcNodesList').innerText(), /not an enrolled worker/);
  assert.equal(await page.locator('#pcNodesList button').count(),2);
  await page.getByRole('button',{name:'Inspect hardware'}).click();
  await page.waitForFunction(() => document.querySelector('#pcNodesInfo').textContent.includes('x86_64'));
  await page.unroute('**/api/pc-nodes');
  const rejected = await page.evaluate(() => api('/api/pc-nodes',{action:'terminal',ip:'-oProxyCommand=bad'}));
  assert.ok(rejected.error);
  console.log('PASS PC dashboard fixture and invalid target refusal');
  // Mesh tab: off by default, nothing preset, bad input refused before anything privileged runs, key field cleared.
  await page.locator('[data-t="mesh"]').click();
  await page.waitForFunction(() => /Not joined|not installed/.test(document.getElementById('meshState').textContent)
    && document.querySelectorAll('.meshT:disabled').length === 5);
  assert.equal(await page.locator('#meshUrl').inputValue(), '');
  assert.equal(await page.locator('#meshKey').getAttribute('type'), 'password');
  assert.equal(await page.locator('.meshT:checked').count(), 0);
  assert.equal(await page.locator('.meshT:disabled').count(), 5);
  await page.fill('#meshUrl', 'http://headscale.example.com');
  await page.fill('#meshKey', 'abcdefghijklmnop1234');
  await page.click('#bMeshJoin');
  await page.waitForFunction(() => /https/.test(document.getElementById('toast').textContent));
  assert.equal(await page.locator('#meshKey').inputValue(), '');
  await page.selectOption('#meshSvc', 'tailscale');
  assert.ok(await page.locator('#meshUrl').isDisabled());
  assert.equal(await page.locator('#meshUrl').inputValue(), '');
  await page.selectOption('#meshSvc', 'headscale');
  assert.ok(!(await page.locator('#meshUrl').isDisabled()));
  const bad = await page.evaluate(() => api('/api/mesh', {action: 'join', url: 'https://hs.example.com', key: 'short'}));
  assert.ok(/pre-auth key/.test(bad.error) && !/short/.test(bad.error));
  assert.ok((await page.evaluate(() => api('/api/mesh', {action: 'set', toggle: 'rm -rf', on: true}))).error);
  console.log('PASS mesh tab: off by default, URL/key validated, key never echoed');
  // Documents: refuse system folders, add a chosen folder, index locally, ask without a model -> cited passages only.
  await page.locator('[data-t="docs"]').click();
  await page.waitForFunction(() => /No folders yet/.test(document.getElementById('dSrc').textContent));
  await page.fill('#dPath', '/etc'); await page.click('#bDocAdd');
  await page.waitForFunction(() => /system or private/.test(document.getElementById('toast').textContent));
  await page.fill('#dPath', tmp + '/cache/victorlinux'); await page.click('#bDocAdd');
  await page.waitForFunction(() => document.getElementById('toast').textContent.split('system or private').length > 2);
  await page.fill('#dPath', tmp + '/notes'); await page.click('#bDocAdd');
  await page.waitForFunction(() => /notes/.test(document.getElementById('dSrc').textContent));
  assert.equal(await page.locator('#dSrc [data-docrm]').count(), 1);
  await page.click('#bDocIndex');
  await page.waitForFunction(() => /Indexed: 2 new or changed/.test(document.getElementById('dJob').textContent), null, {timeout: 15000});
  assert.match(await page.locator('#dJob').innerText(), /keyword only/);
  await page.fill('#dQ', 'Is a cat allowed as a pet?'); await page.click('#bAsk');
  await page.waitForSelector('#dHits .hit');
  assert.match(await page.locator('#dHits .hit').first().innerText(), /lease\.md/);
  assert.match(await page.locator('#dAnswer').innerText(), /Start a model/);
  if (process.env.VICTOR_SHOTS_DIR) { fs.mkdirSync(process.env.VICTOR_SHOTS_DIR, {recursive: true});
   await page.screenshot({path: path.join(process.env.VICTOR_SHOTS_DIR, 'documents-1366.png'), fullPage: true}); }
  console.log('PASS documents tab: refuses /etc and the session-token folder, indexes a chosen folder, cites passages offline');
  await page.locator('[data-t="remote"]').click();
  await page.locator('#rEn').check(); await page.locator('#rTls').check();
  await page.locator('#rBind').fill('100.64.0.9'); await page.locator('#rPort').fill('9090');
  await page.locator('#tlsHost').focus(); await page.evaluate(() => refresh());
  assert.equal(await page.locator('#rBind').inputValue(), '100.64.0.9');
  assert.equal(await page.locator('#rPort').inputValue(), '9090');
  assert.equal(await page.locator('#rEn').isChecked(), true);
  assert.equal(await page.locator('#rTls').isChecked(), true);
  console.log('PASS polling preserves unsaved remote settings');
  assert.equal(await page.locator('#bMeshBind').innerText(), 'Bind to Mesh + HTTPS');
  assert.equal(await page.locator('#bMeshBind').isVisible(), true);
  page.once('dialog', d => d.accept());
  await page.click('#bMeshBind');
  await page.waitForFunction(() => /Mesh/.test(document.getElementById('meshBindState').textContent + document.getElementById('toast').textContent));
  assert.match(await page.locator('#meshBindState').innerText(), /Mesh/);
  const remoteAfterBind = await page.evaluate(() => api('/api/status'));
  assert.equal(remoteAfterBind.settings.remote.enabled, false);
  assert.equal(remoteAfterBind.settings.remote.bind, '127.0.0.1');
  console.log('PASS Server & Access: Bind to Mesh + HTTPS button renders and Mesh-down leaves remote access off');
  await page.locator('[data-t="models"]').click();
  assert.equal(await page.locator('#sCtxAuto').isChecked(), true, 'new installs default to automatic context');
  assert.equal(await page.locator('#sCtx').isDisabled(), true);
  await page.locator('#sCtxAuto').uncheck(); assert.equal(await page.locator('#sCtx').isDisabled(), false);
  await page.locator('#sCtx').fill('8192');
  await page.evaluate(() => refresh()); assert.equal(await page.locator('#sCtx').inputValue(), '8192');
  await page.locator('#bSave').click();
  await page.waitForFunction(() => document.querySelector('#toast').textContent.includes('Settings saved'));
  await page.reload(); await page.waitForFunction(() => document.querySelector('#sCtx').value === '8192');
  assert.equal(await page.locator('#sCtxAuto').isChecked(), false, 'manual context choice persists');
  console.log('PASS runtime settings save and reload');
  // Model library: quantisation from the name, background hash, remember settings, use with saved settings
  await page.waitForFunction(() => document.querySelectorAll('#libTable tr[data-path]').length === 1);
  const libRow = page.locator('#libTable tr[data-path]');
  assert.match(await libRow.innerText(), /tiny-Q4_K_M\.gguf[\s\S]*Q4_K_M[\s\S]*Not hashed yet[\s\S]*Never run/);
  await page.click('#bHashAll');
  await page.waitForFunction(() => /Hashed/.test(document.querySelector('#libTable tr[data-path]').innerText), null, {timeout: 10000});
  await libRow.locator('button[data-lib="remember"]').click();
  await page.waitForFunction(() => /ctx 8192/.test(document.querySelector('#libTable tr[data-path]').innerText));
  await libRow.locator('button[data-lib="apply"]').click();
  await page.waitForFunction(() => /selected/.test(document.querySelector('#libTable tr[data-path]').innerText));
  assert.match(await page.locator('#mSel').inputValue(), /tiny-Q4_K_M\.gguf$/);
  console.log('PASS model library: quant, background hash, remembered settings, apply');
  // Model picker: RAM-fit labels, won't-fit warning (a warning, not a block), on-demand local benchmark
  await page.locator('[data-t="models"]').click();
  await page.waitForFunction(() => / · (Fits|Tight|Won't fit|Fit unknown)/.test([...document.querySelectorAll('#mSel option')].map(o => o.textContent).join('|')));
  assert.match(await page.locator('#mSel option:checked').textContent(), /tiny-Q4_K_M\.gguf.* · Fits/);
  assert.match(await page.locator('#fitList').innerText(), /tiny-Q4_K_M\.gguf[\s\S]*Fits/);
  assert.equal(await page.locator('#fitWarn').isVisible(), false);
  assert.match(await page.locator('#benchOut').innerText(), /no benchmark yet/);
  const benchReply = page.waitForResponse(r => r.url().includes('/api/model-bench'));
  await page.click('#bBench');
  const benchStatus = (await benchReply).status();
  assert.ok([400, 500].includes(benchStatus), 'benchmark without llama-bench reports an error, got ' + benchStatus);
  await page.waitForFunction(() => /llama-bench|llama-server|runtime|Benchmark/.test(document.querySelector('#benchOut').textContent) && !/Benchmarking locally/.test(document.querySelector('#benchOut').textContent));
  await page.route('**/api/model-fit*', async route => {
   const resp = await route.fetch(); const j = await resp.json();
   for (const m of j.models || []) { m.label = "Won't fit (would spill to CPU / swap)"; m.warning = 'Test warning.'; }
   await route.fulfill({response: resp, json: j});
  });
  await page.locator('#sBackend').selectOption('cpu');
  await page.waitForFunction(() => [...document.querySelectorAll('#mSel option')].some(o => /Won't fit \(would spill to CPU \/ swap\)/.test(o.textContent)));
  await page.waitForFunction(() => !document.querySelector('#fitWarn').hidden);
  assert.match(await page.locator('#fitWarn').innerText(), /Warning: tiny-Q4_K_M\.gguf: Won't fit \(would spill to CPU \/ swap\)/);
  await page.unroute('**/api/model-fit*');
  await page.locator('#sBackend').selectOption('auto');
  await page.waitForFunction(() => document.querySelector('#fitWarn').hidden);
  console.log('PASS model picker: RAM-fit labels, won\'t-fit warning, on-demand benchmark button');
  await page.locator('[data-t="dash"]').click();
  await page.locator('#bAdvice').click();
  await page.waitForFunction(() => document.querySelector('#advice').textContent.includes('Memory pool:'));
  assert.equal(await page.locator('#advice').textContent().then(t => t.includes('Optional catalog (not downloaded)')), true);
  console.log('PASS host memory pool and ranked-model advice render');
  // Check this PC: one click from the dashboard, verdict, fixes, saved report; speed test refuses without a loaded model
  await page.click('#bFullCheck');
  await page.waitForSelector('#t-logs.on');
  await page.waitForSelector('#pcVerdict', {timeout: 20000});
  assert.ok(await page.locator('#pcList .chk').count() >= 4);
  assert.match(await page.locator('#pcList').innerText(), /Inference backend[\s\S]*How to fix/);
  assert.match(await page.locator('#pcVerdict').innerText(), /saved as pc-check-[0-9a-f]{12}-\d{8}-\d{6}\.json/);
  assert.ok(fs.readdirSync(tmp + '/data/reports').some(f => /^pc-check-.*\.json$/.test(f)) && fs.existsSync(tmp + '/data/reports/profiles.json'));
  await page.click('#bSpeed');
  await page.waitForFunction(() => /Start a model first/.test(document.querySelector('#toast').textContent));
  console.log('PASS check this PC: verdict, fixes, saved profile, speed test needs a loaded model');
  // Storage tab with several drives at once: internal SSD, external 2 TB exFAT drive, FAT32 stick, locked and duplicate volumes
  await page.unroute('**/api/storage');
  const part = (o) => Object.assign({uuid: 'U', label: '', fstype: 'ext4', size: 1e12, free: 5e11, kind: 'internal-ssd', removable: false, model: '', serial: '',
   mounted: true, mountpoint: '/mnt/victor-vol/x', mounted_ro: false, device_ro: false, locked: false, supported: true, persist_ok: true, ro_ok: true, duplicate_uuid: false}, o);
  const dest = (role, o) => ({role, subpath: '', ref: {uuid: o.uuid}, status: 'active', message: '', path: o.path, writable: true, fstype: o.fstype, free: o.free, persistent: true});
  await page.route('**/api/storage', route => route.fulfill({json: {
   state: {mode: 'persistent', message: 'Persistent storage active on /dev/sdc3 (VICTORDATA).'},
   partitions: [
    part({path: '/dev/sdc3', uuid: 'VD-1', label: 'VICTORDATA', size: 6e10, kind: 'usb-storage', removable: true, model: 'Cruzer', serial: 'SD1', mountpoint: '/mnt/victordata'}),
    part({path: '/dev/nvme0n1p2', uuid: 'SSD-1', label: 'Internal SSD', kind: 'internal-nvme', model: 'Samsung SSD 990', persist_ok: true}),
    part({path: '/dev/sdb1', uuid: 'EXF-1', label: 'Seagate 2TB', fstype: 'exfat', size: 2e12, free: 1.4e12, kind: 'usb-hdd', removable: true, model: 'Expansion', serial: 'NA9', persist_ok: false}),
    part({path: '/dev/sdd1', uuid: 'FAT-1', label: 'CARD', fstype: 'vfat', size: 6.4e10, kind: 'sd-card', persist_ok: false}),
    part({path: '/dev/sde1', uuid: 'LUKS-1', fstype: 'crypto_LUKS', locked: true, supported: false, persist_ok: false, ro_ok: false, mounted: false, mountpoint: null}),
    part({path: '/dev/sdf1', uuid: 'DUP-1', label: 'clone', duplicate_uuid: true, persist_ok: true}),
   ],
   summary: {state: {mode: 'persistent'}, destinations: {
    models: [dest('models', {uuid: 'EXF-1', path: '/mnt/victor-vol/EXF-1/LLM library', fstype: 'exfat', free: 1.4e12})],
    documents: [dest('documents', {uuid: 'SSD-1', path: '/mnt/victor-vol/SSD-1/Documents', fstype: 'ext4', free: 5e11})],
    backups: [Object.assign(dest('backups', {uuid: 'GONE', path: null, fstype: 'ntfs', free: null}), {status: 'missing', message: 'The drive with filesystem GONE (Backup HDD) is not connected.'})]}}}}));
  await page.locator('[data-t="storage"]').click();
  await page.waitForFunction(() => document.querySelectorAll('#stTable tr').length === 7);
  const dsText = await page.locator('#dsTable').innerText();
  assert.match(dsText, /models[\s\S]*active · persistent[\s\S]*LLM library/);
  assert.match(dsText, /backups[\s\S]*missing[\s\S]*not connected/);
  const drivesText = await page.locator('#stTable').innerText();
  assert.match(drivesText, /Seagate 2TB[\s\S]*exfat/); assert.match(drivesText, /files < 4 GiB/); assert.match(drivesText, /locked \(encrypted\)/); assert.match(drivesText, /duplicate UUID/);
  assert.equal(await page.locator('#stTable button[data-use]').count(), 2);          // exFAT/FAT32/locked/duplicate cannot hold app state
  assert.equal(await page.locator('#dsDrive option').count(), 5);                     // locked volume is not offered as a destination
  assert.match(await page.locator('#stState').innerText(), /Persistent/);
  console.log('PASS storage tab: multiple drives, destinations, missing drive, FAT32/locked/duplicate flags');
  const luksPhrase = 'correct horse battery';
  const luksUuid = '11111111-2222-3333-4444-555555555555';
  let luksOpen = false;
  await page.route('**/api/luks/**', route => {
    const url = route.request().url();
    assert.ok(!url.includes(luksPhrase.split(' ')[0]), 'passphrase leaked into the URL');
    if (url.includes('/api/luks/unlock')) {
      const data = route.request().postDataJSON();
      assert.equal(data.passphrase, luksPhrase);
      assert.equal(data.uuid, luksUuid);
      assert.equal(data.keyfile, '');
      luksOpen = true;
      return route.fulfill({json: {ok: true, message: 'Unlocked (LUKS2) and mounted read-write at /mnt/victor-vol/inner.',
        mountpoint: '/mnt/victor-vol/inner', rw: true, version: 2, inner: {uuid: 'inner-uuid', fstype: 'ext4'}}});
    }
    if (url.includes('/api/luks/lock')) {
      assert.equal(route.request().postDataJSON().uuid, luksUuid);
      luksOpen = false;
      return route.fulfill({json: {ok: true, message: 'Locked. It is safe to disconnect the drive.'}});
    }
    return route.fulfill({json: {drives: [{path: '/dev/sdd1', uuid: luksUuid, label: 'SecretDisk', size: 1e12,
      model: 'Enc', serial: 'E1', unlocked: luksOpen, ours: luksOpen, device_ro: false,
      inner: luksOpen ? {fstype: 'ext4', label: 'Models', mountpoint: '/mnt/victor-vol/inner', mounted_ro: false} : null}],
      note: 'Unlocking only opens an existing LUKS1/LUKS2 drive.'}});
  });
  await page.locator('[data-t="luks"]').click();
  await page.waitForFunction(() => /SecretDisk/.test(document.querySelector('#lxTable').textContent));
  assert.equal(await page.locator('#lxPass').getAttribute('type'), 'password');
  await page.fill('#lxPass', luksPhrase);
  await page.click('#lxGo');
  await page.waitForFunction(() => /Unlocked \(LUKS2\)/.test(document.getElementById('toast').textContent));
  assert.equal(await page.locator('#lxPass').inputValue(), '');
  await page.waitForSelector('#lxTable button[data-lock]');
  await page.click('#lxTable button[data-lock]');
  await page.waitForFunction(() => /safe to disconnect/.test(document.getElementById('toast').textContent));
  console.log('PASS encrypted drives tab: passphrase stays out of the URL and the field is cleared');
  // API keys + opt-in phone pairing: off by default, key shown once, QR carries a single-use token and never an API key.
  await page.locator('[data-t="remote"]').click();
  await page.waitForFunction(() => /Pairing is off/.test(document.getElementById('pState').textContent));
  await page.waitForFunction(() => /Off/i.test(document.getElementById('inState').textContent));
  assert.match(await page.locator('#btState').innerText(), /Off/i);
  assert.equal(await page.locator('#btCard').count(), 1);
  assert.equal(await page.locator('#inCard').count(), 1);
  const bg = await page.locator('#inCard').evaluate(el => getComputedStyle(el).backgroundColor);
  assert.notEqual(bg, 'rgb(255, 255, 255)');
  assert.equal(await page.locator('#pQr svg').count(), 0);
  await page.click('#bPair');
  await page.waitForFunction(() => /needs remote access turned on with TLS/.test(document.getElementById('toast').textContent));
  await page.fill('#kName', 'Laptop'); await page.fill('#kExp', '30'); await page.fill('#kRpm', '60'); await page.click('#bKNew');
  await page.waitForSelector('#kNewVal');
  const apiKey = (await page.locator('#kNewVal').innerText()).trim();
  assert.match(apiKey, /^victor-[A-Za-z0-9_-]{40,}$/);
  await page.waitForFunction(() => /Laptop/.test(document.getElementById('kTable').textContent) && /60\/min/.test(document.getElementById('kTable').textContent));
  require('node:child_process').execFileSync('openssl', ['req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
    '-keyout', tmp + '/data/server/tls/key.pem', '-out', tmp + '/data/server/tls/cert.pem', '-days', '2', '-subj', '/CN=victorlinux'],
    {stdio: 'ignore', env: {...process.env, OPENSSL_CONF: '/dev/null'}, cwd: (fs.mkdirSync(tmp + '/data/server/tls', {recursive: true}), tmp)});
  assert.equal((await page.evaluate(() => api('/api/remote', {enabled: true, bind: '100.64.0.9', port: 9443, tls: true}))).ok, true);
  await page.evaluate(() => loadKeys());
  await page.waitForFunction(() => document.getElementById('pHost').value === '100.64.0.9');
  await page.click('#bPair');
  await page.waitForSelector('#pQr svg');
  const pq = await page.locator('#pQr').innerText();
  assert.match(pq, /https:\/\/100\.64\.0\.9:9443/);
  assert.match(pq, /([0-9a-f]{2}:){31}[0-9a-f]{2}/);
  assert.equal((await page.locator('#pQr').innerHTML()).includes(apiKey), false, 'QR area must never contain an API key');
  await page.waitForFunction(() => /Pairing window open/.test(document.getElementById('pState').textContent));
  if (process.env.VICTOR_SHOTS_DIR) { fs.mkdirSync(process.env.VICTOR_SHOTS_DIR, {recursive: true});
   await page.screenshot({path: path.join(process.env.VICTOR_SHOTS_DIR, 'api-keys-pairing-1366.png'), fullPage: true}); }
  await page.click('#bPairStop');
  await page.waitForFunction(() => /Pairing is off/.test(document.getElementById('pState').textContent) && !document.querySelector('#pQr svg'));
  page.once('dialog', d => d.accept());
  await page.locator('#kTable [data-krev]').first().click();
  await page.waitForFunction(() => !/Laptop/.test(document.getElementById('kTable').textContent));
  assert.equal((await page.evaluate(() => api('/api/remote/revoke', {}))).ok, true);
  await page.evaluate(() => refresh());
  console.log('PASS API keys (named, expiry, limit, shown once, revoke) and opt-in phone pairing QR without an API key');


  // Storage health + encrypted backup round trip (gpg, passphrase never echoed), guided restore with confirmation.
  await page.locator('[data-t="storage"]').click();
  await page.click('#bHealth');
  await page.waitForFunction(() => /VictorLinux data/.test(document.getElementById('hList').textContent));
  assert.match(await page.locator('#hSum').innerText(), /OK|Warning|Problem|Unknown/);
  await page.fill('#bkPass', 'short'); await page.fill('#bkPass2', 'short'); await page.click('#bBackup');
  await page.waitForFunction(() => /at least 10 characters/.test(document.getElementById('toast').textContent));
  await page.fill('#bkPass', 'blue lantern river 42'); await page.fill('#bkPass2', 'blue lantern river 42'); await page.click('#bBackup');
  await page.waitForFunction(() => /Encrypted backup saved: .* no secrets/.test(document.getElementById('toast').textContent), null, {timeout: 20000});
  assert.equal(await page.locator('#bkPass').inputValue(), '');
  const bk = fs.readdirSync(tmp + '/data/backups').filter(n => n.endsWith('.vlbak'));
  assert.equal(bk.length, 1);
  assert.ok(!fs.readFileSync(tmp + '/data/backups/' + bk[0]).includes('ctx'), 'backup must be encrypted');
  await page.locator('#bkTable input[name="bk"]').first().check();
  assert.equal(await page.locator('#bkRestoreRow').isVisible(), false);
  await page.fill('#bkRPass', 'wrong passphrase!'); await page.click('#bInspect');
  await page.waitForFunction(() => /Wrong passphrase/.test(document.getElementById('bkOut').textContent), null, {timeout: 20000});
  assert.equal(await page.locator('#bkRestoreRow').isVisible(), false);
  await page.fill('#bkRPass', 'blue lantern river 42'); await page.click('#bInspect');
  await page.waitForFunction(() => /Verified: \d+ files/.test(document.getElementById('bkOut').textContent), null, {timeout: 20000});
  assert.match(await page.locator('#bkOut').innerText(), /config\/settings\.json/);
  assert.doesNotMatch(await page.locator('#bkOut').innerText(), /secrets\.json/);
  await page.click('#bRestore');
  await page.waitForFunction(() => /Tick the box/.test(document.getElementById('toast').textContent));
  await page.check('#bkSure');
  page.once('dialog', d => d.accept());
  await page.click('#bRestore');
  await page.waitForFunction(() => /Restored \d+ files/.test(document.getElementById('bkOut').textContent), null, {timeout: 20000});
  if (process.env.VICTOR_SHOTS_DIR) { fs.mkdirSync(process.env.VICTOR_SHOTS_DIR, {recursive: true});
   await page.screenshot({path: path.join(process.env.VICTOR_SHOTS_DIR, 'storage-health-backups-1366.png'), fullPage: true}); }
  console.log('PASS storage health, encrypted backup, wrong-passphrase refusal, verified two-step restore');
  // Linked devices: seed a local gateway key with a Model Link policy, then Edit/Save, Pause/Resume and Revoke.
  // Uses the real Control Center on 127.0.0.1; no phone, mesh, or extra network. Fields are the ones on main
  // (model allowlist, scope, requests per minute). Do not depend on later concurrency or token-budget controls.
  const consoleErrors = [];
  const onConsole = msg => { if (msg.type() === 'error') consoleErrors.push(msg.text()); };
  page.on('console', onConsole);
  const created = await page.evaluate(() => api('/api/keys', {action: 'create', name: 'Linked fixture phone', expires_days: 0, rpm: 60}));
  assert.equal(created.ok, true);
  assert.ok(created.key && created.key.id, 'fixture key id missing');
  const fixtureId = created.key.id;
  const seeded = await page.evaluate(id => api('/api/link', {action: 'set', id, models: '*', scope: 'private', rpm: 60}), fixtureId);
  assert.equal(seeded.ok, true);
  await page.locator('[data-t="link"]').click();
  await page.waitForFunction(() => /Linked fixture phone/.test(document.getElementById('lkTable').textContent)
    && document.querySelector('#lkTable [data-lk="edit"]'));
  assert.match(await page.locator('#lkTable').innerText(), /Linked fixture phone[\s\S]*all models[\s\S]*Mesh or LAN \(HTTPS\)[\s\S]*60\/min/);
  assert.equal(await page.locator('#lkTable [data-lk="edit"]').count(), 1);
  assert.equal(await page.locator('#lkTable [data-lk="pause"]').count(), 1);
  assert.equal(await page.locator('#lkTable [data-lk="revoke"]').count(), 1);
  assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(11, 15, 26)');
  await page.click('#lkTable [data-lk="edit"]');
  await page.waitForFunction(() => !document.getElementById('lkEdit').hidden
    && document.getElementById('lkEditName').textContent === 'Linked fixture phone');
  assert.equal(await page.locator('#lkAll').isChecked(), true);
  assert.equal(await page.locator('#lkScope').inputValue(), 'private');
  assert.equal(await page.locator('#lkRpm').inputValue(), '60');
  await page.locator('#lkAll').uncheck();
  await page.waitForFunction(() => {
    const box = document.querySelector('#lkModels input[data-m="tiny-Q4_K_M.gguf"]');
    return box && !box.disabled;
  });
  assert.equal(await page.locator('#lkModels input[data-m="tiny-Q4_K_M.gguf"]').isChecked(), true);
  await page.selectOption('#lkScope', 'mesh');
  await page.fill('#lkRpm', '12');
  await page.click('#lkSave');
  await page.waitForFunction(() => document.getElementById('lkEdit').hidden
    && /tiny-Q4_K_M\.gguf/.test(document.getElementById('lkTable').textContent)
    && /Mesh only/.test(document.getElementById('lkTable').textContent)
    && /12\/min/.test(document.getElementById('lkTable').textContent));
  await page.waitForFunction(() => /Saved\. It applies to this device's next request/.test(document.getElementById('toast').textContent));
  let linkState = await page.evaluate(() => api('/api/link'));
  assert.equal(linkState.devices.length, 1);
  assert.equal(linkState.devices[0].id, fixtureId);
  assert.deepEqual(linkState.devices[0].policy.models, ['tiny-Q4_K_M.gguf']);
  assert.equal(linkState.devices[0].policy.scope, 'mesh');
  assert.equal(linkState.devices[0].rpm, 12);
  assert.equal(linkState.devices[0].policy.paused, false);
  await page.click('#lkTable [data-lk="edit"]');
  await page.waitForFunction(() => !document.getElementById('lkEdit').hidden);
  assert.equal(await page.locator('#lkAll').isChecked(), false);
  assert.equal(await page.locator('#lkScope').inputValue(), 'mesh');
  assert.equal(await page.locator('#lkRpm').inputValue(), '12');
  await page.fill('#lkRpm', '99');
  await page.click('#lkCancel');
  await page.waitForFunction(() => document.getElementById('lkEdit').hidden);
  assert.match(await page.locator('#lkTable').innerText(), /12\/min/);
  await page.click('#lkTable [data-lk="pause"]');
  await page.waitForFunction(() => /paused/.test(document.getElementById('lkTable').textContent)
    && document.querySelector('#lkTable [data-lk="resume"]'));
  await page.waitForFunction(() => /Paused\. The device gets/.test(document.getElementById('toast').textContent));
  linkState = await page.evaluate(() => api('/api/link'));
  assert.equal(linkState.devices[0].policy.paused, true);
  await page.click('#lkTable [data-lk="resume"]');
  await page.waitForFunction(() => document.querySelector('#lkTable [data-lk="pause"]')
    && !/paused/.test(document.getElementById('lkTable').textContent));
  await page.waitForFunction(() => /Resumed/.test(document.getElementById('toast').textContent));
  linkState = await page.evaluate(() => api('/api/link'));
  assert.equal(linkState.devices[0].policy.paused, false);
  page.once('dialog', d => { assert.match(d.message(), /Revoke this device/); d.dismiss(); });
  await page.click('#lkTable [data-lk="revoke"]');
  await page.waitForFunction(() => /Linked fixture phone/.test(document.getElementById('lkTable').textContent)
    && document.querySelector('#lkTable [data-lk="revoke"]'));
  linkState = await page.evaluate(() => api('/api/link'));
  assert.equal(linkState.devices.length, 1);
  page.once('dialog', d => { assert.match(d.message(), /Revoke this device/); d.accept(); });
  await page.click('#lkTable [data-lk="revoke"]');
  await page.waitForFunction(() => /No linked devices yet/.test(document.getElementById('lkTable').textContent));
  await page.waitForFunction(() => /Device revoked/.test(document.getElementById('toast').textContent));
  linkState = await page.evaluate(() => api('/api/link'));
  assert.equal(linkState.devices.length, 0);
  const lightOnLink = await page.evaluate(() => [...document.querySelectorAll('#t-link *')].filter(el => el.offsetParent !== null).map(el => {
    const m = getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []; const [r, g, b, a = 1] = m.map(Number);
    return {el: el.tagName + '#' + el.id + '.' + el.className, r, g, b, a}; }).filter(c => c.a > 0.3 && c.r > 200 && c.g > 200 && c.b > 200).map(c => c.el));
  assert.deepEqual(lightOnLink, [], 'light background on Linked devices after Edit/Pause/Revoke');
  assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(11, 15, 26)');
  assert.equal(await page.locator('#bDs').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(0, 229, 255)');
  page.off('console', onConsole);
  assert.deepEqual(consoleErrors, [], 'console errors on Linked devices');
  assert.deepEqual(errors, []);
  // Continuity: directional grants through the Control Center, against the real coordinator and simulated phones.
  const {execFileSync} = require('node:child_process');
  const simEnv = {...env, VICTOR_SIMPHONE_STATE: tmp + '/simphones.json'};
  const sim = (...args) => JSON.parse(execFileSync('python3', [path.resolve(__dirname, 'continuity_simphones.py'), ...args], {env: simEnv}).toString());
  await page.locator('[data-t="continuity"]').click();
  await page.waitForFunction(() => /not running/.test(document.getElementById('ctWarn').textContent));
  assert.equal(await page.locator('#ctGrant').isDisabled(), true);
  assert.match(await page.locator('#ctBadge').innerText(), /Coordinator off/);
  await page.locator('[data-t="fleet"]').click();
  await page.click('#fStart');
  await page.waitForFunction(() => /running on 127\.0\.0\.1/.test(document.getElementById('fOut').textContent), null, {timeout: 15000});
  const phones = sim('pair', 'Sim phone A', 'Sim phone B');
  const phoneA = phones['Sim phone A'], phoneB = phones['Sim phone B'];
  assert.ok(phoneA && phoneB && phoneA !== phoneB);
  await page.locator('[data-t="continuity"]').click();
  await page.waitForFunction(() => /2 paired peer/.test(document.getElementById('ctStatus').textContent));
  assert.match(await page.locator('#ctBadge').innerText(), /Sharing off/);
  assert.match(await page.locator('#ctWarn').innerText(), /sharing is off/i);
  assert.equal(await page.locator('#ctPeer option').count(), 2);
  await page.click('#ctShareOn');
  await page.waitForFunction(() => /Sharing on/.test(document.getElementById('ctBadge').textContent));
  assert.equal((await page.evaluate(() => api('/api/continuity'))).continuity_sharing, true);
  // A refused privilege is surfaced as an error and creates no grant.
  await page.evaluate(() => { const o = document.createElement('option'); o.value = 'root'; o.textContent = 'root'; document.getElementById('ctCap').appendChild(o); });
  await page.selectOption('#ctCap', 'root');
  await page.click('#ctGrant');
  await page.waitForFunction(() => /never granted/.test(document.getElementById('ctGrantErr').textContent));
  assert.equal((await page.evaluate(() => api('/api/continuity'))).grants.length, 0);
  await page.evaluate(() => document.querySelector('#ctCap option[value="root"]').remove());
  // A missing expiry is refused.
  await page.selectOption('#ctCap', 'files');
  await page.fill('#ctTtl', '');
  await page.click('#ctGrant');
  await page.waitForFunction(() => /expiry/.test(document.getElementById('ctGrantErr').textContent));
  await page.fill('#ctTtl', '60');
  const grantFor = async (peer, cap) => {
   await page.selectOption('#ctPeer', peer);
   await page.selectOption('#ctDir', 'phone_to_pc');
   await page.selectOption('#ctCap', cap);
   await page.click('#ctGrant');
   await page.waitForFunction(([id, c]) => [...document.querySelectorAll('#ctGrants tr[data-grant]')].some(r => r.dataset.peer === id && r.textContent.includes(c)), [peer, cap]);
  };
  await grantFor(phoneA, 'files');
  await grantFor(phoneB, 'files');
  await page.waitForFunction(() => document.querySelectorAll('#ctGrants tr[data-grant]').length === 2);
  assert.match(await page.locator('#ctGrants').innerText(), /Sim phone A[\s\S]*Phone to PC[\s\S]*files[\s\S]*active/);
  assert.equal(sim('ask', phoneA, 'phone_to_pc', 'files').allowed, true);
  assert.equal(sim('ask', phoneA, 'phone_to_pc', 'sms').allowed, false);
  assert.equal(sim('ask', phoneB, 'phone_to_pc', 'files').allowed, true);
  // Revoke one grant of phone A (dismiss, then accept the confirmation).
  page.once('dialog', d => { assert.match(d.message(), /Revoke this grant/); d.dismiss(); });
  await page.click(`#ctGrants tr[data-peer="${phoneA}"] [data-ct="revoke"]`);
  assert.equal((await page.evaluate(() => api('/api/continuity'))).grants.length, 2);
  page.once('dialog', d => { assert.match(d.message(), /Revoke this grant/); d.accept(); });
  await page.click(`#ctGrants tr[data-peer="${phoneA}"] [data-ct="revoke"]`);
  await page.waitForFunction(() => document.querySelectorAll('#ctGrants tr[data-grant]').length === 1);
  // Grant phone A again, open a request, then revoke the peer: phone B keeps its grant.
  await grantFor(phoneA, 'clipboard');
  const reqA2 = sim('ask', phoneA, 'phone_to_pc', 'clipboard');
  assert.equal(reqA2.allowed, true);
  page.once('dialog', d => { assert.match(d.message(), /Revoke all Continuity grants for this peer/); d.accept(); });
  await page.click(`#ctGrants tr[data-peer="${phoneA}"] [data-ct="revoke-peer"]`);
  await page.waitForFunction(id => { const rows = [...document.querySelectorAll('#ctGrants tr[data-grant]')]; return rows.length === 1 && rows[0].dataset.peer === id; }, phoneB);
  assert.equal(sim('state', phoneA, reqA2.request_id).state, 'cancelled');
  assert.equal(sim('ask', phoneA, 'phone_to_pc', 'clipboard').allowed, false);
  assert.equal(sim('ask', phoneB, 'phone_to_pc', 'files').allowed, true);
  await page.click('#ctRefresh');
  await page.waitForFunction(() => /grant matched/.test(document.getElementById('ctDecisions').textContent)
    && /peer revoked/.test(document.getElementById('ctDecisions').textContent));
  assert.match(await page.locator('#ctDecisions').innerText(), /sms/);
  const ctState = await page.evaluate(() => api('/api/continuity'));
  assert.ok(ctState.decisions.length > 0 && ctState.decisions.every(d => !('payload' in d) && !('token' in d)));
  await page.click('#ctShareOff');
  await page.waitForFunction(() => /Sharing off/.test(document.getElementById('ctBadge').textContent));
  assert.equal(sim('ask', phoneB, 'phone_to_pc', 'files').allowed, false);
  const lightOnContinuity = await page.evaluate(() => [...document.querySelectorAll('#t-continuity *')].filter(el => el.offsetParent !== null).map(el => {
    const m = getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []; const [r, g, b, a = 1] = m.map(Number);
    return {el: el.tagName + '#' + el.id + '.' + el.className, r, g, b, a}; }).filter(c => c.a > 0.3 && c.r > 200 && c.g > 200 && c.b > 200).map(c => c.el));
  assert.deepEqual(lightOnContinuity, [], 'light background on Continuity');
  assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(11, 15, 26)');
  await page.locator('[data-t="fleet"]').click();
  await page.click('#fStop'); await sleep(1500);
  console.log('PASS Continuity: offline notice, sharing toggle, refused root grant, missing expiry, directional grants, revoke grant, revoke peer keeps the other peer, redacted decision log, palette');
  // Setup Buddy: toggleable offline VictorLinux setup guide, ROCm WARNING rule, confirmation gate, offline fallback, dark neon palette.
  await page.locator('[data-t="setup_buddy"]').click();
  await page.waitForFunction(() => /Setup Buddy off/.test(document.getElementById('sbBadge').textContent));
  assert.equal(await page.locator('#sbBody').isHidden(), true);
  await page.click('#sbOn');
  await page.waitForFunction(() => /Setup Buddy on/.test(document.getElementById('sbBadge').textContent));
  assert.equal(await page.locator('#sbBody').isVisible(), true);
  assert.equal(await page.locator('#sbSteps button').count(), 5);
  assert.doesNotMatch(await page.locator('#t-setup_buddy').innerText(), new RegExp('part' + 'ner', 'i'));
  // Mock a check result with ROCm WARNING + Vulkan PASS + model-answer PASS to verify the ROCm WARNING rule rendering.
  await page.route('**/api/setup-buddy/check', route => route.fulfill({json: {
    ok: true,
    last_checked_at: '2026-12-27T14:40:00-05:00',
    step_statuses: {pc_checks: 'PASS', gpu_vulkan_rocm: 'WARNING', llama_cpp: 'PASS', local_model: 'PASS', self_test: 'WARNING'},
    checks: {
      summary: {passed: 5, warnings: 1, failed: 0, overall: 'PASS', rocm_warning_applied: true},
      checks: [
        {id: 'os', status: 'PASS', message: 'Operating system detected'},
        {id: 'gpu', status: 'PASS', message: 'Graphics hardware detected'},
        {id: 'vulkan', status: 'PASS', message: 'Vulkan sees an AMD graphics device'},
        {id: 'rocm', status: 'WARNING', message: 'ROCm did not report a GPU. Vulkan passed and the model answered, so this is a warning, not a failed setup.'},
        {id: 'model-answer', status: 'PASS', message: 'Local model answered a test prompt on 127.0.0.1'},
      ]
    }
  }}));
  await page.click('#sbRunChecks');
  await page.waitForFunction(() => /Overall: PASS/.test(document.getElementById('sbOverallPill').textContent));
  assert.match(await page.locator('#sbRocmBanner').innerText(), /ROCm WARNING rule active/);
  assert.match(await page.locator('#sbChecksTable tr[data-sb-check="rocm"]').innerText(), /WARNING/);
  await page.unroute('**/api/setup-buddy/check');
  // Confirmation gate on download_model step: clicking without ticking confirm must be refused.
  await page.locator('#sbSteps button[data-sb-step="local_model"]').click();
  await page.waitForFunction(() => /Choose a local model/.test(document.getElementById('sbStepTitle').textContent));
  assert.equal(await page.locator('#sbConfirmRow').isVisible(), true);
  await page.click('#sbAction');
  await page.waitForFunction(() => /Explicit confirmation is required/.test(document.getElementById('sbActionOut').textContent));
  await page.check('#sbConfirm');
  await page.click('#sbAction');
  await page.waitForFunction(() => /Confirmation recorded/.test(document.getElementById('sbActionOut').textContent));
  // Offline local brain Q&A fallback when no model is running.
  await page.fill('#sbQuestion', 'Explain the ROCm warning rule');
  await page.click('#sbAsk');
  await page.waitForFunction(() => !document.getElementById('sbAnswer').hidden && /not running/i.test(document.getElementById('sbAnswerNotice').textContent));
  assert.match(await page.locator('#sbAnswer').innerText(), /Vulkan/);
  const lightOnSetupBuddy = await page.evaluate(() => [...document.querySelectorAll('#t-setup_buddy *')].filter(el => el.offsetParent !== null).map(el => {
    const m = getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []; const [r, g, b, a = 1] = m.map(Number);
    return {el: el.tagName + '#' + el.id + '.' + el.className, r, g, b, a}; }).filter(c => c.a > 0.3 && c.r > 200 && c.g > 200 && c.b > 200).map(c => c.el));
  assert.deepEqual(lightOnSetupBuddy, [], 'light background on Setup Buddy');
  await page.click('#sbOff');
  await page.waitForFunction(() => /Setup Buddy off/.test(document.getElementById('sbBadge').textContent));
  assert.equal(await page.locator('#sbBody').isHidden(), true);
  console.log('PASS Setup Buddy: default off, toggle on/off, 5 steps, ROCm WARNING rule, download confirmation gate, offline Q&A fallback, dark neon palette');
  // Phone Boost: off by default, per-phone opt-in, pinned HTTPS to a simulated phone model server, unreachable status.
  {
   const {spawn: spawnPb} = require('node:child_process');
   const phone = spawnPb('python3', [path.resolve(__dirname, 'phone_boost_simphone.py'), 'serve'], {env});
   const phoneInfo = await new Promise((resolve, reject) => { let buf = ''; phone.stdout.on('data', b => { buf += b; if (buf.includes('\n')) resolve(JSON.parse(buf.split('\n')[0])); }); phone.on('exit', c => reject(new Error('sim phone exited ' + c))); });
   try {
    await page.locator('[data-t="phone_boost"]').click();
    await page.waitForFunction(() => /Phone Boost is off/.test(document.getElementById('pbWarn').textContent));
    assert.equal(await page.locator('#pbState').innerText(), 'Off');
    let pb = await page.evaluate(() => api('/api/phone-boost'));
    assert.equal(pb.enabled, false); assert.equal(pb.selected, null);
    assert.match(await page.locator('#t-phone_boost').innerText(), /unmeasured/);
    await page.locator('[data-t="fleet"]').click();
    await page.click('#fStart');
    await page.waitForFunction(() => /running on 127\.0\.0\.1/.test(document.getElementById('fOut').textContent), null, {timeout: 15000});
    const pbPhones = sim('pair', 'Boost phone');
    const boostId = pbPhones['Boost phone'];
    await page.locator('[data-t="phone_boost"]').click();
    await page.waitForFunction(id => document.querySelector(`#pbTable tr[data-phone="${id}"]`), boostId);
    pb = await page.evaluate(() => api('/api/phone-boost'));
    assert.equal(pb.enabled, false, 'pairing a phone must not turn Phone Boost on');
    await page.click('#pbOn');
    await page.waitForFunction(() => document.getElementById('pbState').textContent === 'On');
    const editBtn = `#pbTable tr[data-phone="${boostId}"] [data-pb="edit"]`;
    await page.click(editBtn);
    await page.waitForSelector('#pbEdit:not([hidden])');
    await page.fill('#pbEndpoint', 'https://8.8.8.8:8080');
    await page.fill('#pbPin', phoneInfo.pin_sha256);
    await page.fill('#pbModel', phoneInfo.model);
    await page.check('#pbOptIn');
    await page.click('#pbSave');
    await page.waitForFunction(() => /public internet/.test(document.getElementById('pbEditErr').textContent));
    await page.fill('#pbEndpoint', 'https://127.0.0.1:' + phoneInfo.port);
    await page.fill('#pbKey', 'browser-phone-key');
    await page.click('#pbSave');
    await page.waitForFunction(id => { const r = document.querySelector(`#pbTable tr[data-phone="${id}"]`); return r && /yes/.test(r.children[3].textContent); }, boostId);
    assert.equal(await page.locator('#pbEdit').isVisible(), false);
    assert.doesNotMatch(await page.content(), /browser-phone-key/);
    await page.click(`#pbTable tr[data-phone="${boostId}"] [data-pb="select"]`);
    await page.waitForFunction(id => { const r = document.querySelector(`#pbTable tr[data-phone="${id}"]`); return r && /selected/.test(r.textContent); }, boostId);
    await page.click(`#pbTable tr[data-phone="${boostId}"] [data-pb="check"]`);
    await page.waitForFunction(id => { const r = document.querySelector(`#pbTable tr[data-phone="${id}"]`); return r && /reachable/.test(r.textContent) && !/unreachable/.test(r.textContent); }, boostId);
    await page.fill('#pbPrompt', 'hello from the browser');
    await page.click('#pbAsk');
    await page.waitForFunction(() => /sim-phone answer to: hello from the browser/.test(document.getElementById('pbAnswer').textContent));
    phone.kill('SIGUSR1'); await sleep(300);
    await page.click('#pbCheckAll');
    await page.waitForFunction(id => { const r = document.querySelector(`#pbTable tr[data-phone="${id}"]`); return r && /unreachable/.test(r.textContent); }, boostId);
    await page.click('#pbAsk');
    await page.waitForFunction(() => /Nothing was sent anywhere else/.test(document.getElementById('pbAnswer').textContent));
    phone.kill('SIGUSR1'); await sleep(300);
    const lightOnBoost = await page.evaluate(() => [...document.querySelectorAll('#t-phone_boost *')].filter(el => el.offsetParent !== null).map(el => {
      const m = getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []; const [r, g, b, a = 1] = m.map(Number);
      return {el: el.tagName + '#' + el.id + '.' + el.className, r, g, b, a}; }).filter(c => c.a > 0.3 && c.r > 200 && c.g > 200 && c.b > 200).map(c => c.el));
    assert.deepEqual(lightOnBoost, [], 'light background on Phone Boost');
    page.once('dialog', d => d.accept());
    await page.click(`#pbTable tr[data-phone="${boostId}"] [data-pb="remove"]`);
    await page.waitForFunction(id => { const r = document.querySelector(`#pbTable tr[data-phone="${id}"]`); return r && /not set/.test(r.textContent); }, boostId);
    await page.click('#pbOff');
    await page.waitForFunction(() => document.getElementById('pbState').textContent === 'Off');
    await page.locator('[data-t="fleet"]').click();
    await page.click('#fStop'); await sleep(1500);
    console.log('PASS Phone Boost: off by default, pairing does not enable, public address refused, per-phone opt-in, select, pinned check, prompt answered by simulated phone, unreachable shown with no fallback, remove, palette');
   } finally { phone.kill(); }
  }
  await page.locator('[data-t="storage"]').click();
  console.log('PASS Linked devices: Edit/Save allowlist+scope+rpm, Pause/Resume, Revoke confirm, palette, no page or console errors');
  // Brand palette: #0B0F1A background, #00E5FF primary accent, #FF2BD6 secondary accent; no light surfaces anywhere.
  assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(11, 15, 26)');
  assert.equal(await page.locator('#bDs').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(0, 229, 255)');
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--mag').trim().toLowerCase()), '#ff2bd6');
  for (const tab of await page.locator('#nav button').evaluateAll(bs => bs.map(b => b.dataset.t))) {
   await page.locator(`[data-t="${tab}"]`).click();
   const light = await page.evaluate(() => [...document.querySelectorAll('body *')].filter(el => el.offsetParent !== null || el.tagName === 'HEADER').map(el => {
     const m = getComputedStyle(el).backgroundColor.match(/[\d.]+/g) || []; const [r, g, b, a = 1] = m.map(Number);
     return {el: el.tagName + '#' + el.id + '.' + el.className, r, g, b, a}; }).filter(c => c.a > 0.3 && c.r > 200 && c.g > 200 && c.b > 200).map(c => c.el));
   assert.deepEqual(light, [], `light background on ${tab}`);
  }
  await page.locator('[data-t="privacy"]').click();
  await page.waitForFunction(() => /not proven|Offline is not proven|sampler has not written/i.test(
    document.getElementById('pvTitle').textContent + ' ' + document.getElementById('pvBadge').textContent));
  assert.equal(await page.locator('#pvTiles .tile').count(), 4);
  for (const label of ['Internet', 'Local network', 'Mesh', 'Inbound'])
    assert.match(await page.locator('#pvTiles').innerText(), new RegExp(label, 'i'));
  assert.equal(await page.evaluate(() => getComputedStyle(document.body).backgroundColor), 'rgb(11, 15, 26)');
  console.log('PASS privacy tab: four groups, no offline claim without a ledger');
  console.log('PASS brand palette (#0B0F1A / #00E5FF / #FF2BD6), no light backgrounds on any tab');
  // Status dashboard: six live tiles (model, backend, API + bind, storage + drives, RAM, VRAM), no loading placeholders left.
  await page.locator('[data-t="dash"]').click();
  await page.evaluate(() => refresh());
  await page.waitForFunction(() => !document.querySelector('#tiles .skel'));
  assert.equal(await page.locator('#tiles .tile').count(), 6);
  for (const id of ['k-model', 'k-backend', 'k-api', 'k-storage', 'k-ram', 'k-vram'])
   assert.ok((await page.locator(`#${id} .v`).innerText()).trim().length > 0, id + ' empty');
  assert.match(await page.locator('#k-api .sub').innerText(), /127\.0\.0\.1:\d+ · local only/);
  assert.match(await page.locator('#k-storage .sub').innerText(), /6 drives · 3 destinations/);
  assert.match(await page.locator('#k-backend .v').innerText(), /^(CPU|Vulkan|CUDA|HIP|None)$/);
  assert.match(await page.locator('#upd').innerText(), /updated/);
  console.log('PASS status dashboard tiles: model, backend, API bind, storage drives, RAM, VRAM');
  // Keyboard: roving tabindex, arrows/Home/End switch tabs, visible cyan focus ring.
  await page.locator('#tab-dash').focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'tab-models');
  assert.equal(await page.locator('#t-models').isVisible(), true);
  await page.keyboard.press('End'); assert.equal(await page.locator('#t-logs').isVisible(), true);
  await page.keyboard.press('Home'); assert.equal(await page.locator('#t-dash').isVisible(), true);
  assert.equal(await page.locator('#nav button[tabindex="0"]').count(), 1);
  assert.equal(await page.evaluate(() => getComputedStyle(document.activeElement).outlineColor), 'rgb(0, 229, 255)');
  console.log('PASS keyboard tab navigation and focus ring');
  // Error state: a failed status request shows a banner with Retry; Retry recovers.
  await page.route('**/api/status', route => route.abort());
  await page.evaluate(() => refresh());
  await page.waitForSelector('#connErr');
  assert.equal(await page.locator('#upd').innerText(), 'offline');
  // Failed status polls (every 4 s) must update the banner text in place, not replace the banner:
  // replacing it detached the Retry button mid-click. Drive extra failed polls directly, no sleeps.
  const retryButton = await page.locator('#bRetry').elementHandle();
  for (let i = 0; i < 3; i++) await page.evaluate(() => refresh());
  await page.waitForFunction(() => /attempts; retrying every 4 s/.test(document.querySelector('#connErr').textContent));
  assert.equal(await retryButton.evaluate(el => el.isConnected && el === document.querySelector('#bRetry')), true,
    'Retry button was replaced by a failed status poll');
  assert.equal(await page.locator('#connErr').count(), 1);
  // Recovery must come from the Retry button. A plain unroute-then-click races the 4 s poll: if the poll
  // succeeds first, the banner is gone and the click waits forever. So keep status failing inside the page,
  // then restore it and press Retry in one task, where no timer can run in between.
  await page.evaluate(() => {
    const real = window.fetch;
    window.fetch = (url, opts) => String(url).includes('/api/status') ? Promise.reject(new TypeError('offline')) : real(url, opts);
    window.__restoreFetch = () => { window.fetch = real; };
  });
  await page.unroute('**/api/status');
  await page.evaluate(() => { window.__restoreFetch(); document.querySelector('#bRetry').click(); });
  await page.waitForFunction(() => !document.querySelector('#connErr') && /updated/.test(document.querySelector('#upd').textContent));
  console.log('PASS connection error banner and retry');
  if (process.env.VICTOR_SHOTS_DIR) {
   fs.mkdirSync(process.env.VICTOR_SHOTS_DIR, {recursive: true});
   for (const [width, height] of [[1366, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    for (const tab of await page.locator('#nav button').evaluateAll(bs => bs.map(b => b.dataset.t))) {
     await page.locator(`[data-t="${tab}"]`).click(); await sleep(250);
     await page.screenshot({path: path.join(process.env.VICTOR_SHOTS_DIR, `control-center-${tab}-${width}.png`), fullPage: true});
    }
   }
  }
  if (process.env.VICTOR_STORAGE_SCREENSHOT) {
   await page.setViewportSize({width: 1366, height: 1100});
   await page.screenshot({path: process.env.VICTOR_STORAGE_SCREENSHOT, fullPage: true});
  }
  for (const width of [1366, 768, 390]) {
   await page.setViewportSize({width, height: 900});
   for (const tab of await page.locator('#nav button').evaluateAll(bs => bs.map(b => b.dataset.t))) {
    await page.locator(`[data-t="${tab}"]`).click();
    assert.equal(await page.locator(`#t-${tab}`).isVisible(), true);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true,
      `horizontal page overflow: ${width}px / ${tab}`);
   }
   assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme), 'dark');
   assert.equal(await page.locator('#nav button').first().evaluate(el => parseFloat(getComputedStyle(el).borderRadius) >= 16), true);
  }
  await page.emulateMedia({colorScheme: 'dark'});
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme), 'dark');
  // Remote storage (optional): a card inside the Storage tab, off by default, credentials never echoed back.
  await page.locator('[data-t="storage"]').click();
  await page.waitForSelector('#t-storage #rsCard');
  await page.waitForFunction(() => document.getElementById('rsState').textContent === 'Remote storage off');
  assert.equal(await page.locator('#rsBody').isVisible(), false);
  assert.match(await page.locator('#rsRule').innerText(), /never used for AI inference or as a model fallback/);
  assert.equal(await page.locator('#nav button[data-t="remote_storage"]').count(), 0);   // not a separate tab
  await page.click('#rsOn');
  await page.waitForFunction(() => document.getElementById('rsState').textContent === 'Remote storage on');
  assert.equal(await page.locator('#rsBody').isVisible(), true);
  assert.equal(await page.locator('#rsPass').getAttribute('type'), 'password');
  const rsSecret = 'ui-secret-' + Date.now();
  const rsResponses = [];
  page.on('response', async r => { if (r.url().includes('/api/remote-storage')) { try { rsResponses.push(await r.text()); } catch (e) {} } });
  await page.selectOption('#rsProto', 'smb');
  await page.fill('#rsName', 'Test NAS');
  await page.fill('#rsHost', 'nas.invalid');
  await page.fill('#rsShare', 'docs');
  await page.fill('#rsUser', 'me');
  await page.fill('#rsPass', rsSecret);
  await page.click('#rsAdd');                       // refused: saving credentials needs the confirmation
  await page.waitForFunction(() => /Confirm/.test(document.getElementById('toast').textContent));
  assert.equal(await page.locator('#rsTable tr[data-remote]').count(), 0);
  await page.check('#rsConfirmCreds');
  await page.check('.rsRole[value="documents"]');
  await page.fill('#rsPass', rsSecret);
  await page.click('#rsAdd');
  await page.waitForSelector('#rsTable tr[data-remote="test-nas"]');
  const rsRow = await page.locator('#rsTable tr[data-remote="test-nas"]').innerText();
  assert.match(rsRow, /\/\/nas\.invalid\/docs/);
  assert.match(rsRow, /credentials saved/);
  assert.equal(await page.locator('#rsPass').inputValue(), '');
  assert.equal((await page.content()).includes(rsSecret), false, 'password echoed into the page');
  assert.equal(rsResponses.some(t => t.includes(rsSecret)), false, 'password returned by the API');
  const rsBg = await page.locator('#rsCard').evaluate(el => getComputedStyle(el).backgroundColor);
  assert.notEqual(rsBg, 'rgb(255, 255, 255)');
  page.once('dialog', d => d.accept());
  await page.click('#rsTable tr[data-remote="test-nas"] button[data-rs-act="remove"]');
  await page.waitForFunction(() => !document.querySelector('#rsTable tr[data-remote="test-nas"]'));
  await page.click('#rsOff');
  await page.waitForFunction(() => document.getElementById('rsState').textContent === 'Remote storage off');
  console.log('PASS remote storage card in Storage: off by default, files-only rule, credential confirmation, no password echo, remove');
  await page.evaluate(() => { sessionStorage.tab = 'obsolete-tab'; });
  await page.reload(); await page.waitForSelector('#t-dash.on');
  assert.deepEqual(errors, []);
  assert.deepEqual(foreign, [], 'external network requests');
  if (process.env.VICTOR_UI_SCREENSHOT) {
   await page.setViewportSize({width: 1366, height: 900});
   await page.screenshot({path: process.env.VICTOR_UI_SCREENSHOT, fullPage: true});
  }
  console.log('PASS all tabs, rounded navigation, 3 widths, dark with either host preference, stale tab recovery, no JS errors');
 } catch (e) { console.error(e.stack); process.exitCode = 1; }
 finally {
  if (browser) await browser.close();
  cc.kill();
  await new Promise(resolve => { if (cc.exitCode !== null) resolve(); else cc.once('exit', resolve); });
  fs.rmSync(tmp, {recursive: true, force: true});
 }
})();

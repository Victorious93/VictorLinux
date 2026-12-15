// Offline proof tab: a seeded snapshot (what the root monitor would write) rendered in the real Control Center.
// Checks the honest states: traffic, clean zero, and "not measuring" (never a zero) when the monitor is gone.
const {withControlCenter, shots, assert, fs} = require('./ext_browser_lib');
const now = () => Date.now() / 1000;
const snap = (entries, extra) => Object.assign({version: 1, written: now(), boot_time: now() - 600, counting_since: now() - 590, table_present: true,
 counters: {out_new: entries.filter(e => e.dir === 'out').reduce((a, e) => a + e.count, 0), in_new: entries.filter(e => e.dir === 'in').reduce((a, e) => a + e.count, 0)},
 entries, procs: {'tcp|1.1.1.1|443|1000': {names: ['curl'], first_seen: now() - 30, last_seen: now() - 2}}, resets: [], error: ''}, extra || {});
const e = (dir, addr, proto, port, count, iface, uid) => ({dir, family: 4, addr, proto, port, uid: dir === 'out' ? uid : null, iface, count, first_seen: now() - 60, last_seen: now() - 3});
(async () => {
 try {
  let file;
  const seed = async (tmp, env) => {
   file = tmp + '/netproof.json'; env.VICTOR_NETPROOF_SNAPSHOT = file;
   fs.writeFileSync(file, JSON.stringify(snap([e('out', '1.1.1.1', 'tcp', 443, 2, 'eth0', 1000), e('out', '192.168.1.1', 'udp', 53, 5, 'eth0', 0),
    e('out', '100.64.0.9', 'tcp', 22, 1, 'tailscale0', 1000), e('in', '192.168.1.50', 'tcp', 8080, 4, 'wlan0')])));
  };
  await withControlCenter(18797, {}, seed, async page => {
   await page.locator('[data-t="netproof"]').click();
   await page.waitForSelector('#t-netproof.on');
   await page.waitForFunction(() => /2 connection attempts to the internet/.test(document.getElementById('npHead').textContent));
   assert.equal(await page.evaluate(() => document.getElementById('npVerdict').className), 'npv traffic');
   assert.equal(await page.textContent('#npInet'), '2');
   assert.equal(await page.textContent('#npLan'), '5');
   assert.equal(await page.textContent('#npMesh'), '1');
   assert.equal(await page.textContent('#npIn'), '4');
   const text = await page.textContent('#npTables');
   for (const want of ['1.1.1.1:443', 'HTTPS', 'curl', '192.168.1.1:53', 'DNS', '100.64.0.9:22', '192.168.1.50', 'Inbound']) assert.ok(text.includes(want), want);
   await shots(page, 'offline-proof');
   // clean boot: a zero is shown only because the monitor says it is measuring
   fs.writeFileSync(file, JSON.stringify(snap([e('out', '192.168.1.1', 'udp', 53, 1, 'eth0', 0)])));
   await page.waitForFunction(() => /^0 connection attempts to the internet/.test(document.getElementById('npHead').textContent), null, {timeout: 9000});
   assert.equal(await page.evaluate(() => document.getElementById('npVerdict').className), 'npv clean');
   // monitor gone: no zero
   fs.rmSync(file);
   await page.waitForFunction(() => document.getElementById('npHead').textContent === 'Not measuring', null, {timeout: 9000});
   assert.equal(await page.textContent('#npInet'), '–');
   assert.match(await page.textContent('#npWarn'), /not running/);
   assert.notEqual(await page.evaluate(() => document.getElementById('npVerdict').className), 'npv clean');
  });
  console.log('browser_netproof: ok');
 } catch (err) { console.error(err); process.exit(1); }
})();

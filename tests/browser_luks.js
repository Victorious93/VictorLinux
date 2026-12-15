// Encrypted drives tab: unlock an existing LUKS drive with a passphrase, see the volume inside, lock it again.
// The privileged side is covered by tests/test_luks_unlock.py and tests/test_luks_loop.py; here the real Control Center page is driven
// against mocked /api/luks/* answers, and the browser side is checked: the passphrase is cleared before the request, travels only in the
// POST body, is never kept in storage or a URL, and the screen keeps the dark neon brand with no external requests.
const {withControlCenter, shots, assert} = require('./ext_browser_lib');
const UUID = '0a1b2c3d-1111-4222-8333-444455556666';
const locked = {uuid: UUID, path: '/dev/sdb1', label: null, size: 2e11, kind: 'usb-hdd', model: 'Passport', serial: 'WX1', unlocked: false, ours: false, device_ro: false, inner: null};
const open = {...locked, unlocked: true, ours: true, inner: {uuid: 'INNER-1', path: '/dev/mapper/victor-luks-x', label: 'Vault', fstype: 'ext4', mountpoint: '/mnt/victor-vol/INNER-1', mounted_ro: false, free: 5e10, size: 2e11}};
(async () => {
 try {
  await withControlCenter(18797, {}, null, async page => {
   let drives = [locked]; const posts = [];
   await page.route('**/api/luks/state', route => route.fulfill({json: {drives, note: 'x'}}));
   await page.route('**/api/luks/unlock', route => { const b = route.request().postDataJSON(); posts.push(['unlock', b, route.request().url()]);
    if (b.passphrase === 'wrong pass') return route.fulfill({status: 400, json: {ok: false, error: 'Wrong passphrase or key file. Nothing was changed.'}});
    drives = [open]; route.fulfill({json: {ok: true, message: 'Unlocked (LUKS2) and mounted read-write at /mnt/victor-vol/INNER-1.'}}); });
   await page.route('**/api/luks/lock', route => { posts.push(['lock', route.request().postDataJSON(), route.request().url()]); drives = [locked]; route.fulfill({json: {ok: true, message: 'Locked. It is safe to disconnect the drive.'}}); });
   await page.locator('[data-t="luks"]').click();
   await page.waitForSelector('#t-luks.on #lxTable tr td');
   assert.match(await page.textContent('#lxTable'), /\/dev\/sdb1[\s\S]*locked/);
   assert.equal(await page.locator('#lxDrive option').count(), 1);
   assert.equal(await page.getAttribute('#lxPass', 'type'), 'password');
   // either passphrase or key file, never both and never neither
   await page.click('#lxGo');
   await page.waitForFunction(() => /passphrase or a key file/.test(document.getElementById('toast').textContent));
   await page.fill('#lxPass', 'x'); await page.fill('#lxKey', '/tmp/k'); await page.click('#lxGo');
   await page.waitForFunction(() => /either the passphrase or a key file/i.test(document.getElementById('toast').textContent));
   assert.equal(posts.length, 0);
   await page.fill('#lxKey', '');
   // wrong passphrase: error shown, field already cleared, nothing unlocked
   await page.fill('#lxPass', 'wrong pass'); await page.check('#lxRo'); await page.click('#lxGo');
   await page.waitForFunction(() => /Wrong passphrase/.test(document.getElementById('toast').textContent));
   assert.equal(await page.inputValue('#lxPass'), '');
   assert.deepEqual(posts[0][1], {uuid: UUID, passphrase: 'wrong pass', keyfile: '', readonly: true});
   assert.match(await page.textContent('#lxTable'), /locked/);
   // right passphrase
   await page.fill('#lxPass', 'right pass'); await page.uncheck('#lxRo'); await page.click('#lxGo');
   await page.waitForFunction(() => /Unlocked \(LUKS2\)/.test(document.getElementById('toast').textContent));
   await page.waitForFunction(() => /unlocked: ext4 Vault at \/mnt\/victor-vol\/INNER-1/.test(document.getElementById('lxTable').textContent));
   assert.equal(await page.inputValue('#lxPass'), '');
   assert.match(await page.textContent('#lxBadge'), /1 of 1 unlocked/);
   assert.equal(posts[1][1].readonly, false);
   for (const [, , url] of posts) assert.ok(!/right pass|wrong pass/.test(url), 'passphrase in a URL');
   const kept = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, document.cookie, location.href]));
   assert.ok(!/right pass|wrong pass/.test(kept), 'passphrase kept in the browser');
   await shots(page, 'encrypted-drives');
   // lock
   await page.click('#lxTable button[data-lock]');
   await page.waitForFunction(() => /Locked\./.test(document.getElementById('toast').textContent));
   await page.waitForFunction(() => /locked/.test(document.getElementById('lxTable').textContent) && !document.querySelector('#lxTable button[data-lock]'));
   assert.deepEqual(posts[2].slice(0, 2), ['lock', {uuid: UUID}]);
  });
  console.log('browser_luks: ok');
 } catch (e) { console.error(e); process.exit(1); }
})();

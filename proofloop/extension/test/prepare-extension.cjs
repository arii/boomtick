'use strict';
// Shared extension sandbox preparation for the ProofLoop integration
// entrypoints (#1646): copy the extension without its tests, mint an
// extension id from a fresh RSA key, stamp the manifest key, add the
// caller's host permissions, and open the observer shadow root for
// assertions. Host-permission policy stays with each caller.
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

function prepareExtension(root, tmp, hostPermissions, afterCopy) {
  const dir = path.join(tmp, 'ext');
  fs.cpSync(path.join(root, 'extension'), dir, { recursive: true, filter: (s) => !s.includes(`${path.sep}test`) });
  if (afterCopy) afterCopy(dir);
  const { publicKey } = crypto.generateKeyPairSync('rsa', { modulusLength: 2048 });
  const der = publicKey.export({ type: 'spki', format: 'der' });
  const id = [...crypto.createHash('sha256').update(der).digest().subarray(0, 16)].map((b) => String.fromCharCode(97 + (b >> 4)) + String.fromCharCode(97 + (b & 15))).join('');
  const mf = JSON.parse(fs.readFileSync(path.join(dir, 'manifest.json'), 'utf8'));
  mf.key = der.toString('base64');
  mf.host_permissions.push(...hostPermissions);
  fs.writeFileSync(path.join(dir, 'manifest.json'), JSON.stringify(mf));
  const o = path.join(dir, 'assist/observer.js');
  fs.writeFileSync(o, fs.readFileSync(o, 'utf8').replace('attachShadow({ mode: "closed" })', 'attachShadow({ mode: "open" })'));
  return { dir, id };
}

module.exports = { prepareExtension };

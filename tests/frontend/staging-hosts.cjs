/* Standalone smoke check against a running local staging proxy and its public CA certificate. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const https = require('node:https');

const ca = fs.readFileSync(process.env.AYO_STAGING_CA_FILE);
const wifiHost = process.env.AYO_WIFI_HOST || 'ayo-staging.invalid';
const httpPort = Number(process.env.AYO_STAGING_HTTP_PORT || 8080);
const httpsPort = Number(process.env.AYO_STAGING_HTTPS_PORT || 8443);
const wifiPort = Number(process.env.AYO_STAGING_WIFI_PORT || 18444);

function status(client, port, host, path = '/api/health', servername) {
  const tls = client === https ? {ca, servername} : {};
  return new Promise((resolve, reject) => {
    const req = client.get({
      hostname: '127.0.0.1', port, path, headers: {Host: host}, ...tls,
    }, response => {
      response.resume();
      resolve(response.statusCode);
    });
    req.setTimeout(5000, () => req.destroy(new Error('Staging request timed out')));
    req.on('error', reject);
  });
}

(async () => {
  assert.equal(await status(http, httpPort, '127.0.0.1'), 308);
  assert.equal(await status(http, httpPort, 'unknown.invalid'), 421);
  assert.equal(await status(https, httpsPort, '127.0.0.1'), 200);
  assert.equal(await status(https, httpsPort, 'localhost', '/api/health', 'localhost'), 200);
  assert.equal(await status(https, httpsPort, 'unknown.invalid', '/api/health', 'localhost'), 421);
  assert.equal(await status(https, wifiPort, wifiHost, '/api/health', wifiHost), 200);
  assert.equal(await status(https, wifiPort, wifiHost, '/api/ready', wifiHost), 404);
  assert.equal(await status(https, wifiPort, wifiHost, '/api/moderation/queue', wifiHost), 404);
  assert.equal(await status(https, wifiPort, 'unknown.invalid', '/api/health', wifiHost), 421);
  console.log('PASS trusted staging hostname, redirect and operator-route checks');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

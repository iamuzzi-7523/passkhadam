import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { apiFetch, extractErrorMessage, parseJsonResponse } from '../src/utils/api.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');
const srcRoot = path.join(frontendRoot, 'src');

function readSrc(relPath) {
  return fs.readFileSync(path.join(srcRoot, relPath), 'utf8');
}

const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}

// Mock minimal localStorage for apiFetch calls in Node
if (typeof globalThis.localStorage === 'undefined') {
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
}

// =========================================================================
// Issue 1: Remove 1-click simulate scan from Employer & Government Portals
// =========================================================================
test('Issue 1: QRImageUploader removes all 1-click simulation UI and endpoints while preserving drag/drop & file upload', () => {
  const qr = readSrc('components/common/QRImageUploader.jsx');
  for (const forbidden of [
    'onSimulatePreset',
    'isSimulating',
    'simulateError',
    'handleSimulateScan',
    '1-Click Simulate',
    'Or 1-Click Simulation',
    'Zero-Camera Demonstration Mode',
    'Simulate Fresh Worker QR',
    '/demo-worker-qr',
    '/worker/presentation/demo-qr',
  ]) {
    assert.equal(qr.includes(forbidden), false, `QRImageUploader.jsx must not include "${forbidden}"`);
  }
  assert.match(qr, /onDrop=/, 'Drag-and-drop handler must remain intact');
  assert.match(qr, /onDragOver=/, 'Drag-over handler must remain intact');
  assert.match(qr, /type="file"/, 'File upload input must remain intact');
  assert.match(qr, /onVerify/, 'File verification callback must remain intact');
});

test('Issue 1: EmployerPortal and GovernmentPortal do not pass simulation props or render simulate QR buttons', () => {
  const emp = readSrc('components/employer/EmployerPortal.jsx');
  const gov = readSrc('components/government/GovernmentPortal.jsx');
  for (const [label, code] of [['EmployerPortal.jsx', emp], ['GovernmentPortal.jsx', gov]]) {
    for (const forbidden of ['onSimulatePreset', '1-Click Simulate', 'Simulate Fresh Worker QR', 'demo-worker-qr']) {
      assert.equal(code.includes(forbidden), false, `${label} must not contain "${forbidden}"`);
    }
    assert.match(code, /<QRImageUploader/, `${label} must still render QRImageUploader`);
  }
});

// =========================================================================
// Issue 2: Credential issuance loading loop / timeout / abort / safe parsing
// =========================================================================
test('Issue 2 (runtime): extractErrorMessage handles strings, FastAPI validation arrays, objects, and fallbacks', () => {
  assert.equal(extractErrorMessage('Custom error'), 'Custom error');
  assert.equal(
    extractErrorMessage([{ loc: ['body', 'title'], msg: 'Field required' }, { loc: ['body', 'worker_did'], msg: 'Invalid DID' }]),
    'Field required, Invalid DID'
  );
  assert.equal(extractErrorMessage([{ loc: ['body', 'skills'] }]), 'body.skills: invalid');
  assert.equal(extractErrorMessage({ message: 'Database locked' }), 'Database locked');
  assert.equal(extractErrorMessage({ msg: 'Token expired' }), 'Token expired');
  assert.equal(extractErrorMessage(null, 'Fallback msg'), 'Fallback msg');
});

test('Issue 2 (runtime): parseJsonResponse parses valid JSON and safely wraps non-JSON/HTML error bodies', async () => {
  const jsonRes = new Response(JSON.stringify({ id: 'cred-1', status: 'ACTIVE' }), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
  assert.deepEqual(await parseJsonResponse(jsonRes), { id: 'cred-1', status: 'ACTIVE' });

  const htmlErrRes = new Response('<html><body>502 Bad Gateway</body></html>', { status: 502 });
  const parsedErr = await parseJsonResponse(htmlErrRes);
  assert.equal(parsedErr.detail, 'Server error (HTTP 502)');

  const emptyRes = new Response(null, { status: 204 });
  assert.deepEqual(await parseJsonResponse(emptyRes), {});
  assert.deepEqual(await parseJsonResponse({ text: async () => '', status: 200 }), {});
});

test('Issue 2 (runtime): apiFetch aborts hung requests via timeoutMs and strips custom options from fetch init', async () => {
  const origFetch = globalThis.fetch;
  globalThis.localStorage.setItem('pk_token', 'test-jwt-token');
  let capturedInit = null;

  globalThis.fetch = (_url, init) => {
    capturedInit = init;
    return new Promise((_resolve, reject) => {
      init.signal.addEventListener('abort', () => {
        const err = new Error('The operation was aborted');
        err.name = 'AbortError';
        reject(err);
      });
    });
  };

  try {
    await assert.rejects(
      () => apiFetch('/api/v1/employer/credentials/issue', {
        method: 'POST',
        body: { worker_did: 'did:pk:123', title: 'Welder' },
        timeoutMs: 40,
      }),
      /Request timed out after/
    );
    assert.ok(capturedInit, 'fetch should have been called');
    assert.equal('timeoutMs' in capturedInit, false, 'timeoutMs must be stripped before calling fetch');
    assert.equal(capturedInit.headers.Authorization, 'Bearer test-jwt-token');
    assert.equal(capturedInit.headers['Content-Type'], 'application/json');
    assert.equal(typeof capturedInit.body, 'string');
  } finally {
    globalThis.fetch = origFetch;
    globalThis.localStorage.removeItem('pk_token');
  }
});

test('Issue 2 (runtime): apiFetch respects external AbortSignal cancellation cleanly', async () => {
  const origFetch = globalThis.fetch;
  const external = new AbortController();

  globalThis.fetch = (_url, init) => new Promise((_resolve, reject) => {
    init.signal.addEventListener('abort', () => {
      const err = new Error('Modal closed');
      err.name = 'AbortError';
      reject(err);
    });
  });

  try {
    setTimeout(() => external.abort(), 20);
    await assert.rejects(
      () => apiFetch('/api/v1/employer/credentials/issue', {
        method: 'POST',
        body: { title: 'Mason' },
        timeoutMs: 5000,
        signal: external.signal,
      }),
      (err) => err && (err.name === 'AbortError' || /abort|closed/i.test(String(err)))
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

test('Issue 2: EmployerPortal & GovernmentPortal credential issuance always clear loading state with finally, timeoutMs, abort cleanup, and inline feedback', () => {
  const emp = readSrc('components/employer/EmployerPortal.jsx');
  const gov = readSrc('components/government/GovernmentPortal.jsx');

  assert.match(emp, /credAbortRef/);
  assert.match(emp, /openCredModal/);
  assert.match(emp, /closeCredModal/);
  assert.match(emp, /credSuccessMsg/);
  assert.match(emp, /credError/);
  assert.match(emp, /Issuing Credential\.\.\./);
  assert.match(emp, /\/api\/v1\/employer\/credentials\/issue/);
  assert.match(emp, /timeoutMs:\s*25000/);
  assert.match(emp, /parseJsonResponse/);
  assert.match(emp, /extractErrorMessage/);
  assert.match(emp, /finally\s*\{[\s\S]*?setIssuingCred\(false\)/);
  assert.match(emp, /verified_certifications/);

  assert.match(gov, /timeoutMs:\s*25000/);
  assert.match(gov, /parseJsonResponse/);
  assert.match(gov, /extractErrorMessage/);
  assert.match(gov, /finally\s*\{[\s\S]*?setIssuingCred\(false\)/);
});

// =========================================================================
// Issue 3: Admin Suspend Officer (Active -> Suspended) & preserved controls
// =========================================================================
test('Issue 3: AdminPortal fixes officer suspension flow with normalized status checks, inline errors, endpoint sync, and state refresh', () => {
  const admin = readSrc('components/admin/AdminPortal.jsx');

  assert.match(admin, /officerSuspendError/);
  assert.match(admin, /handleCloseOfficerSuspend/);
  assert.match(admin, /submitOfficerSuspend/);
  assert.match(admin, /handleReactivateOfficer/);
  assert.match(admin, /handleUpdateOfficerStatus/);
  assert.match(admin, /\(off\.status\s*\|\|\s*''\)\.trim\(\)\.toUpperCase\(\)/);
  assert.match(admin, /\/api\/v1\/admin\/government-officers\/\$\{officerId\}\/status/);
  assert.match(admin, /status:\s*'SUSPENDED'/);
  assert.match(admin, /timeoutMs:\s*25000/);
  assert.match(admin, /await fetchOfficers\(\)/);
  assert.match(admin, /await fetchAuditLogs\(\)/);
  // Ensure Resend Token and Reactivate remain intact
  assert.match(admin, /Resend Token/);
  assert.match(admin, /Reactivate/);
});

// =========================================================================
// Issue 4: Employer Category "More Info Required" & Re-review UI roundtrip
// =========================================================================
test('Issue 4: EmployerPortal renders More Info Required prompt/status and submits clarification to re-enter review', () => {
  const emp = readSrc('components/employer/EmployerPortal.jsx');

  assert.match(emp, /showMoreInfoModal/);
  assert.match(emp, /selectedCatReqForInfo/);
  assert.match(emp, /moreInfoResponse/);
  assert.match(emp, /moreInfoError/);
  assert.match(emp, /submittingMoreInfo/);
  assert.match(emp, /handleOpenMoreInfoModal/);
  assert.match(emp, /handleCloseMoreInfoModal/);
  assert.match(emp, /handleSubmitMoreInfo/);
  assert.match(emp, /\/api\/v1\/employer\/categories\/\$\{selectedCatReqForInfo\.id\}\/respond/);
  assert.match(emp, /employer_response/);
  assert.match(emp, /requested_information/);
  assert.match(emp, /MORE_INFO_REQUIRED/);
  assert.match(emp, /PENDING_REVIEW/);
  assert.match(emp, /replace\(\/_\/g,\s*' '\)/);
  assert.match(emp, /Provide More Info/);
});

test('Issue 4: AdminPortal category review shows requested prompt, employer clarification, history, and uses /review endpoint while keeping approve/disable intact', () => {
  const admin = readSrc('components/admin/AdminPortal.jsx');

  assert.match(admin, /catDecisionError/);
  assert.match(admin, /\/api\/v1\/admin\/category-requests\/\$\{selectedCatReq\.id\}\/review/);
  assert.match(admin, /PENDING_REVIEW/);
  assert.match(admin, /MORE_INFO_REQUIRED/);
  assert.match(admin, /INFO PROVIDED/);
  assert.match(admin, /requested_information/);
  assert.match(admin, /employer_response/);
  assert.match(admin, /clarification_history/);
  assert.match(admin, /Decide Category Scope/);
  // Approve / Disable / Discontinue / Request More Info decisions remain intact
  assert.match(admin, /REQUEST_MORE_INFO/);
  assert.match(admin, /Approve/);
  assert.match(admin, /DISABLE/);
  assert.match(admin, /Discontinue Category/);
});

// =========================================================================
// Issue 5: Corporate Onboarding fields & Admin Org Standing Review visibility
// =========================================================================
test('Issue 5: AuthPage and AuthModal keep PAN/CIN/Reg No and Registration Ref No distinct and collect all 5 org onboarding fields', () => {
  const authPage = readSrc('components/common/AuthPage.jsx');
  const authModal = readSrc('components/common/AuthModal.jsx');

  for (const [label, code] of [['AuthPage.jsx', authPage], ['AuthModal.jsx', authModal]]) {
    assert.match(code, /orgRefNo/, `${label} must use dedicated orgRefNo state`);
    assert.match(code, /orgRegNo/, `${label} must use dedicated orgRegNo state`);
    assert.match(code, /regName/, `${label} must bind Contact Person Name to regName`);
    assert.match(code, /regPhone/, `${label} must bind Official Phone Number to regPhone`);
    assert.match(code, /value=\{orgRegNo\}/, `${label} must bind PAN/CIN/Registration input to orgRegNo`);
    assert.match(code, /value=\{orgRefNo\}/, `${label} must bind Registration Ref input to orgRefNo`);
    assert.match(code, /contact_person:\s*regRole === 'EMPLOYER'\s*\?\s*regName\.trim\(\)/, `${label} must submit contact_person from regName`);
    assert.match(code, /registration_number:\s*regRole === 'EMPLOYER'\s*\?\s*\(cleanOrgRegNo/, `${label} must submit registration_number prioritizing cleanOrgRegNo`);
    assert.match(code, /registration_ref_number:\s*regRole === 'EMPLOYER'\s*\?\s*\(cleanOrgRefNo/, `${label} must submit registration_ref_number prioritizing cleanOrgRefNo`);
    assert.match(code, /PAN \/ CIN \/ Registration Number/, `${label} must label PAN / CIN / Registration Number`);
    assert.match(code, /Registration Ref Number/, `${label} must label Registration Ref Number`);
  }
});

test('Issue 5: AdminPortal displays all 5 onboarding registration fields in Org queues and Decide Organization Standing modal', () => {
  const admin = readSrc('components/admin/AdminPortal.jsx');

  assert.match(admin, /orgDecisionError/);
  assert.match(admin, /Decide Organization Standing/);
  for (const field of [
    'contact_person',
    'official_email',
    'official_phone',
    'registration_number',
    'registration_ref_number',
  ]) {
    assert.match(admin, new RegExp(field), `AdminPortal.jsx must display "${field}"`);
  }
  // Ensure Pending Org Reviews approve/disable remain intact
  assert.match(admin, /Pending Org Reviews/);
  assert.match(admin, /PENDING_REVIEW/);
});

// Execute tests
let passed = 0;
let failed = 0;
for (const { name, fn } of tests) {
  try {
    await fn();
    console.log(`PASS: ${name}`);
    passed++;
  } catch (err) {
    console.error(`FAIL: ${name}`);
    console.error(err);
    failed++;
  }
}

console.log(`\nSummary: ${passed}/${tests.length} passed, ${failed} failed.`);
if (failed > 0) {
  process.exit(1);
}

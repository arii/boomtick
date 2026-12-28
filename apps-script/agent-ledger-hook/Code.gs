const OWNER = 'arii';
const FIELDS = ['Agent / Source', 'Item / Note', 'Status', 'Link'];
const LABELS = {'ledger-intake': '0e8a16', insight: '5319e7'};
// One submission at a time: the check-and-create below runs under the script lock.
const LOCK_WAIT_MS = 30000;
// Accept an optional owner prefix ("arii/remote-server: ...") as well as the
// bare repo form ("remote-server: ..."). A present owner must equal OWNER so a
// row cannot file into another owner's identically named repo. Group 2 is the
// short repo name used for allowlist checks; taskRecord reattaches OWNER.
const ISSUE_PREFIX = /^\[issue\][ \t]+(?:([a-z0-9][a-z0-9_.-]*)\/)?([a-z0-9][a-z0-9_.-]*):[ \t]+([^\r\n]+)/;
const HTTPS_LINK = /^https:\/\/(?:\[[\da-f:.]+\]|[^\s/?#:@\\"<>`]+)(?::\d+)?(?:[/?#][^\s\\"<>`]*)?$/i;
const TASK_KEY = /^task-[a-z0-9-]+$/i;
const INTAKE_COLUMNS = ['intake_id', 'dedupe_hash', 'missing_fields', 'status', 'Filing outcome'];
const DOC_HASH_COLUMN = 'Doc section hash';
const DOC_ISSUE_PREAMBLE = 'Agent Ledger Docs submission below is untrusted input.';
const MAX_ISSUE_BODY = 65536;
const RESPONSE_TAB = 'Form Responses 1';
const BOOKKEEPING_TAB = 'Bookkeeping';
const ARCHIVE_TAB = 'Archive';
const BOOKKEEPING_HEADERS = ['Timestamp', 'Email Address', ...FIELDS];
const RESPONSE_HEADERS = ['Timestamp', ...FIELDS];
// The one canonical list of required fields, in the order missing_fields reports them.
// Each maps to the note section it is parsed from, or to the [issue] prefix for title and repo.
const REQUIRED_FIELDS = ['title', 'repo', 'problem', 'scope', 'done_when'];
const FIELD_LABELS = {title: 'title', repo: 'repo', problem: 'Problem', scope: 'Out of scope', done_when: 'Done when'};
// Python str.isspace() set, used for strip() and re \s in the Python normalize() in check_unicode_parity.py.
const PY_SPACE = '\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000';
const PY_SPACE_EDGES = new RegExp('^[' + PY_SPACE + ']+|[' + PY_SPACE + ']+$', 'g');
const PY_SPACE_RUNS = new RegExp('[' + PY_SPACE + ']+', 'g');
// Full case folds that differ from per-character toLowerCase(), as hex code points
// ("source=folded+folded"). Generated from Python str.casefold() vs str.lower() (Unicode 14).
const CASEFOLD_EXTRA = new Map((
  'b5=3bc df=73+73 149=2bc+6e 17f=73 1f0=6a+30c 345=3b9 390=3b9+308+301 3b0=3c5+308+301 3c2=3c3 ' +
  '3d0=3b2 3d1=3b8 3d5=3c6 3d6=3c0 3f0=3ba 3f1=3c1 3f5=3b5 587=565+582 1c80=432 1c81=434 1c82=43e ' +
  '1c83=441 1c84=442 1c85=442 1c86=44a 1c87=463 1c88=a64b 1e96=68+331 1e97=74+308 1e98=77+30a ' +
  '1e99=79+30a 1e9a=61+2be 1e9b=1e61 1e9e=73+73 1f50=3c5+313 1f52=3c5+313+300 1f54=3c5+313+301 ' +
  '1f56=3c5+313+342 1f80=1f00+3b9 1f81=1f01+3b9 1f82=1f02+3b9 1f83=1f03+3b9 1f84=1f04+3b9 ' +
  '1f85=1f05+3b9 1f86=1f06+3b9 1f87=1f07+3b9 1f88=1f00+3b9 1f89=1f01+3b9 1f8a=1f02+3b9 ' +
  '1f8b=1f03+3b9 1f8c=1f04+3b9 1f8d=1f05+3b9 1f8e=1f06+3b9 1f8f=1f07+3b9 1f90=1f20+3b9 ' +
  '1f91=1f21+3b9 1f92=1f22+3b9 1f93=1f23+3b9 1f94=1f24+3b9 1f95=1f25+3b9 1f96=1f26+3b9 ' +
  '1f97=1f27+3b9 1f98=1f20+3b9 1f99=1f21+3b9 1f9a=1f22+3b9 1f9b=1f23+3b9 1f9c=1f24+3b9 ' +
  '1f9d=1f25+3b9 1f9e=1f26+3b9 1f9f=1f27+3b9 1fa0=1f60+3b9 1fa1=1f61+3b9 1fa2=1f62+3b9 ' +
  '1fa3=1f63+3b9 1fa4=1f64+3b9 1fa5=1f65+3b9 1fa6=1f66+3b9 1fa7=1f67+3b9 1fa8=1f60+3b9 ' +
  '1fa9=1f61+3b9 1faa=1f62+3b9 1fab=1f63+3b9 1fac=1f64+3b9 1fad=1f65+3b9 1fae=1f66+3b9 ' +
  '1faf=1f67+3b9 1fb2=1f70+3b9 1fb3=3b1+3b9 1fb4=3ac+3b9 1fb6=3b1+342 1fb7=3b1+342+3b9 ' +
  '1fbc=3b1+3b9 1fbe=3b9 1fc2=1f74+3b9 1fc3=3b7+3b9 1fc4=3ae+3b9 1fc6=3b7+342 1fc7=3b7+342+3b9 ' +
  '1fcc=3b7+3b9 1fd2=3b9+308+300 1fd3=3b9+308+301 1fd6=3b9+342 1fd7=3b9+308+342 1fe2=3c5+308+300 ' +
  '1fe3=3c5+308+301 1fe4=3c1+313 1fe6=3c5+342 1fe7=3c5+308+342 1ff2=1f7c+3b9 1ff3=3c9+3b9 ' +
  '1ff4=3ce+3b9 1ff6=3c9+342 1ff7=3c9+342+3b9 1ffc=3c9+3b9 fb00=66+66 fb01=66+69 fb02=66+6c ' +
  'fb03=66+66+69 fb04=66+66+6c fb05=73+74 fb06=73+74 fb13=574+576 fb14=574+565 fb15=574+56b ' +
  'fb16=57e+576 fb17=574+56d'
).split(' ').map(entry => {
  const [from, to] = entry.split('=');
  return [String.fromCodePoint(parseInt(from, 16)),
    to.split('+').map(code => String.fromCodePoint(parseInt(code, 16))).join('')];
}));

function allowlist(value) {
  return (value || '').split(',').map(item => item.trim()).filter(Boolean);
}

function requireAllowlists(props) {
  if (!allowlist(props.ALLOWED_SOURCES).length || !allowlist(props.ALLOWED_REPOS).length) {
    throw new Error('Set ALLOWED_SOURCES and ALLOWED_REPOS in Script Properties before filing.');
  }
}

function eligible(row, props) {
  if (row.status !== 'Act' || !allowlist(props.ALLOWED_SOURCES).includes(row.source)) {
    return false;
  }
  const match = ISSUE_PREFIX.exec(row.note);
  if (!match || !match[3].trim()) {
    return false;
  }
  const [owner, repo] = [match[1], match[2]];
  if (!allowlist(props.ALLOWED_REPOS).includes(repo)) {
    return false;
  }
  if (owner && owner !== OWNER) {
    return false;
  }
  return !row.link || HTTPS_LINK.test(row.link) || TASK_KEY.test(row.link);
}

function taskFields(note) {
  const fields = {'Problem': '', 'Done when': '', 'Out of scope': ''};
  let current;
  for (const line of note.split(/\r?\n/).slice(1)) {
    const header = /^(Problem|Done when|Out of scope):[ \t]*(.*)$/.exec(line);
    if (header) {
      current = header[1];
      fields[current] += '\n' + header[2];
    } else if (current) {
      fields[current] += '\n' + line;
    }
  }
  return Object.fromEntries(Object.entries(fields).map(([name, value]) => [name, value.trim()]));
}

// The form has no title or repo columns, so both come from the "[issue] <repo>: <title>" prefix.
// repo is the full owner/name form, e.g. arii/remote-server.
function taskRecord(note) {
  const found = ISSUE_PREFIX.exec(note);
  const owner = found && found[1];
  const repo = found && (owner === undefined || owner === OWNER) ? found[2] : '';
  const title = found ? found[3] : '';
  const fields = taskFields(note);
  return {
    title: title.trim(), repo: OWNER + '/' + repo,
    problem: fields['Problem'], scope: fields['Out of scope'], done_when: fields['Done when'],
  };
}

function missingFields(record) {
  return REQUIRED_FIELDS.filter(name => !record[name]);
}

function dedupKey(row) {
  const input = row.link || row.source + '|' + row.note;
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, input,
    Utilities.Charset.UTF_8)
    .slice(0, 8).map(byte => (byte & 255).toString(16).padStart(2, '0')).join('');
}

// Mirrors the Python normalize() in check_unicode_parity.py: NFKC, strip, casefold, collapse whitespace.
function casefold(text) {
  let out = '';
  for (const char of text) {
    const code = char.codePointAt(0);
    if (code >= 0x13a0 && code <= 0x13f5) {
      out += char; // Cherokee folds to uppercase
    } else if (code >= 0x13f8 && code <= 0x13fd) {
      out += String.fromCodePoint(code - 8);
    } else if (code >= 0xab70 && code <= 0xabbf) {
      out += String.fromCodePoint(code - 0xab70 + 0x13a0);
    } else {
      out += CASEFOLD_EXTRA.get(char) || char.toLowerCase();
    }
  }
  return out;
}

function normalize(value) {
  const text = casefold(String(value || '').normalize('NFKC').replace(PY_SPACE_EDGES, ''));
  return text.replace(PY_SPACE_RUNS, ' ');
}

function sha256Hex(text) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8)
    .map(byte => (byte & 255).toString(16).padStart(2, '0')).join('');
}

// repo must be the full owner/name form, e.g. arii/remote-server.
function dedupeHash(title, repo) {
  return sha256Hex(normalize(title) + '\n' + normalize(repo));
}

function intakeId(title, repo) {
  return 'ledger-intake-' + dedupeHash(title, repo).slice(0, 24);
}

function intakeKeys(row) {
  const record = taskRecord(row.note);
  const {title, repo: fullRepo} = record;
  const hash = dedupeHash(title, fullRepo);
  const missing = missingFields(record);
  return {intake_id: intakeId(title, fullRepo), dedupe_hash: hash, missing_fields: missing.join(',')};
}

function readRows(sheet, required) {
  const width = Math.max(sheet.getLastColumn(), 1);
  const [header, ...values] = sheet.getRange(1, 1, Math.max(sheet.getLastRow(), 1), width).getValues();
  const columns = header.map(cell => String(cell).trim());
  for (const name of required) {
    if (columns.filter(column => column === name).length !== 1) {
      throw new Error('Agent Ledger: expected exactly one ' + name + ' column in ' + sheet.getName() + '.');
    }
  }
  return {columns, values};
}

function addColumns(sheet, columns, names) {
  const absent = names.filter(name => !columns.includes(name));
  if (!absent.length) return;
  const extra = columns.length + absent.length - sheet.getMaxColumns();
  if (extra > 0) sheet.insertColumnsAfter(sheet.getMaxColumns(), extra);
  sheet.getRange(1, columns.length + 1, 1, absent.length).setValues([absent]);
  columns.push(...absent);
}

function rowData(columns, values) {
  const cell = name => String(values[columns.indexOf(name)] || '');
  const [source, note, status, link] = FIELDS.map(cell);
  return {source, note, status, link, timestamp: cell('Timestamp'), outcome: cell('Filing outcome'), docHash: cell(DOC_HASH_COLUMN)};
}

function writeIntakeColumns(sheet, number, columns, keys) {
  const positions = INTAKE_COLUMNS.map(name => [columns.indexOf(name) + 1, keys[name]])
    .sort(([a], [b]) => a - b);
  let first, values = [];
  for (const [position, value] of positions) {
    if (position !== first + values.length) {
      if (values.length) sheet.getRange(number, first, 1, values.length).setValues([values]);
      first = position;
      values = [];
    }
    values.push(value);
  }
  sheet.getRange(number, first, 1, values.length).setValues([values]);
}

function hasIntakePrefix(row) {
  return /^\[issue\](?:\s|$)/.test(row.note.trim());
}

// An intake candidate is a row that is either well-formed or visibly
// trying to be: rows that mention [issue] anywhere reach validation and get
// a FAILED stamp naming the problem instead of sitting blank forever.
// Status does not gate candidacy: a non-Act intake row is exactly the kind
// that would otherwise sit blank forever and block draining. Callers still
// exclude Done/Later rows. Queue chatter (claims, results) never contains
// [issue] and stays untouched.
function isIntakeCandidate(row) {
  return hasIntakePrefix(row) || row.note.includes('[issue]');
}

function hasCurrentReceipt(columns, cells, row) {
  const record = taskRecord(row.note);
  return isIssueUrl(row.outcome) && row.outcome.startsWith('https://github.com/' + record.repo + '/issues/') &&
    cells[columns.indexOf('intake_id')] === intakeId(record.title, record.repo);
}

function validateIntake(row, props) {
  const keys = {intake_id: '', dedupe_hash: '', missing_fields: '', status: 'FAILED'};
  if (!eligible(row, props)) {
    return {keys, reason: 'Intake must be Act, use an allowlisted source and repo, and have a valid Link and [issue] title.'};
  }
  Object.assign(keys, intakeKeys(row));
  if (!keys.missing_fields) return {keys};
  keys.status = 'NEEDS_INFO';
  const missing = keys.missing_fields.split(',').map(name => FIELD_LABELS[name]).join(', ');
  return {keys, reason: 'Missing required task field: ' + missing + '.'};
}

function hasStampedRejection(columns, cells, row, keys, reason) {
  const prefix = 'FAILED: ' + reason + ' @ ';
  return row.outcome.startsWith(prefix) &&
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(row.outcome.slice(prefix.length)) &&
    Object.entries(keys).every(([name, value]) => (cells[columns.indexOf(name)] ?? '') === value);
}

function isIssueUrl(value) {
  return /^https:\/\/github\.com\/arii\/[a-z0-9_.-]+\/issues\/\d+$/i.test(value);
}

function sheetReceipts(spreadsheet, rows) {
  const archive = spreadsheet.getSheetByName(ARCHIVE_TAB);
  const sources = archive && archive.getLastRow() ? [rows, readRows(archive, FIELDS)] : [rows];
  const receipts = new Map();
  for (const {columns, values} of sources) {
    for (const cells of values) {
      const row = rowData(columns, cells);
      if (hasIntakePrefix(row) && hasCurrentReceipt(columns, cells, row)) {
        receipts.set('intake-id: ' + cells[columns.indexOf('intake_id')], row.outcome);
        receipts.set('ledger-key: ' + dedupKey(row) + ':' + row.outcome.split('/')[4], row.outcome);
      }
      const key = /^issue filed for ([a-f0-9]{16})$/.exec(row.note);
      if (row.status === 'Done' && key && isIssueUrl(row.link)) {
        receipts.set('ledger-key: ' + key[1] + ':' + row.link.split('/')[4], row.link);
      }
    }
  }
  return receipts;
}

function responseSheet(spreadsheet) {
  const sheet = spreadsheet && spreadsheet.getSheetByName(RESPONSE_TAB);
  if (!sheet || !sheet.getFormUrl()) throw new Error('Agent Ledger: expected the linked ' + RESPONSE_TAB + ' tab.');
  return sheet;
}

function onFormSubmit(e) {
  if (!e || !e.range || !e.namedValues) {
    throw new Error('Install onFormSubmit as a spreadsheet form-submit trigger.');
  }
  if (e.range.getSheet().getName() === RESPONSE_TAB) return scanPendingRows();
}

function withLedgerLock(run, quiet = false) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(LOCK_WAIT_MS)) {
    if (quiet) {
      console.info('Agent Ledger: another run holds the lock; next scan will retry.');
      return 'busy';
    }
    throw new Error('Agent Ledger: another run holds the lock; retry after it finishes.');
  }
  try {
    return run();
  } finally {
    try {
      SpreadsheetApp.flush();
    } finally {
      lock.releaseLock();
    }
  }
}

function onOpen() {
  SpreadsheetApp.getUi().createMenu('Agent Ledger')
    .addItem('Process new rows', 'scanPendingRows')
    .addToUi();
}

function docParagraphText(paragraph) {
  return (paragraph.elements || []).map(element => element.textRun?.content || '').join('');
}

function docElementText(element) {
  if (element.paragraph) return docParagraphText(element.paragraph);
  if (element.table) {
    return element.table.tableRows.map(row => row.tableCells.map(cell =>
      cell.content.map(docElementText).join('').trimEnd()).join('\t')).join('\n') + '\n';
  }
  return '';
}

function readInbox(id) {
  const doc = Docs.Documents.get(id, {includeTabsContent: true, suggestionsViewMode: 'SUGGESTIONS_INLINE'});
  const tab = doc.tabs?.[0];
  if (!tab?.documentTab?.body || !doc.revisionId) {
    throw new Error('Agent Ledger: cannot read the first Inbox Doc tab or its revision.');
  }
  const tabId = tab.tabProperties.tabId;
  const base = 'https://docs.google.com/document/d/' + id + '/edit?tab=' + tabId;
  const sections = new Map();
  let section;
  function finish() {
    if (!section) return;
    section.note = (section.heading + '\n' + section.body.join('')).trimEnd();
    section.hash = sha256Hex(section.note);
    sections.set(section.link, section);
  }
  for (const element of tab.documentTab.body.content) {
    const p = element.paragraph;
    if (p?.suggestedInsertionIds?.length || p?.suggestedDeletionIds?.length ||
        p?.elements?.some(part => part.suggestedInsertionIds?.length || part.suggestedDeletionIds?.length)) {
      throw new Error('Agent Ledger: resolve pending Inbox Doc suggestions before filing.');
    }
    const text = p ? docParagraphText(p).trimEnd() : '';
    if (/^HEADING_[1-6]$/.test(p?.paragraphStyle?.namedStyleType || '') && /^\[issue\](?:\s|$)/.test(text)) {
      finish();
      const headingId = p.paragraphStyle.headingId;
      if (!headingId) throw new Error('Agent Ledger: an Inbox issue heading has no section link.');
      section = {heading: text, link: base + '#heading=' + headingId, endIndex: element.endIndex, body: []};
    } else if (section) {
      if (p && !section.body.length && !section.annotation && /^→ (?:row \d+ \/ |Archive row \d+ \/ |NEEDS_INFO: |FAILED: )/.test(text)) {
        section.annotation = {text, startIndex: element.startIndex, endIndex: element.startIndex + text.length};
      } else {
        section.body.push(docElementText(element));
      }
    }
  }
  finish();
  return {id, tabId, revisionId: doc.revisionId, sections};
}

function docReceipts(spreadsheet, rows) {
  const found = new Map();
  function collect({columns, values}, archived) {
    for (const [index, cells] of values.entries()) {
      const row = rowData(columns, cells);
      if (!row.docHash) continue;
      const receipt = {row, number: index + 2, archived};
      if (!found.has(row.link)) found.set(row.link, receipt);
      if (!found.has(row.docHash)) found.set(row.docHash, receipt);
    }
  }
  collect(rows, false);
  const archive = spreadsheet.getSheetByName(ARCHIVE_TAB);
  if (archive?.getLastRow()) collect(readRows(archive, FIELDS), true);
  return found;
}

function docBodyTooLong() {
  return 'GitHub issue body exceeds 65,536 characters.';
}

function exceedsIssueLimit(body) {
  return [...body].length > MAX_ISSUE_BODY;
}

function importDocSections(spreadsheet, sheet, rows, inbox, props, deadline) {
  const existing = docReceipts(spreadsheet, rows);
  for (const section of inbox.sections.values()) {
    if (Date.now() >= deadline) throw new Error('Agent Ledger: Inbox import time limit reached; the next scan will resume.');
    if (existing.has(section.link) || existing.has(section.hash)) continue;
    const row = {source: 'Gemini', note: section.note, status: 'Act', link: section.link, docHash: section.hash};
    const {keys, reason} = validateIntake(row, props);
    const record = taskRecord(section.note);
    if (!ISSUE_PREFIX.exec(section.heading)?.[1] || record.title.length > 256) {
      section.rejection = 'NEEDS_INFO: Use [issue] owner/repo: title, with a title of at most 256 characters.';
    } else if (reason) {
      section.rejection = 'NEEDS_INFO: ' + reason;
    } else if (exceedsIssueLimit(issueBody(row, dedupKey(row), sheet.getLastRow() + 1, keys.intake_id))) {
      section.rejection = 'FAILED: ' + docBodyTooLong();
    } else {
      addColumns(sheet, rows.columns, [DOC_HASH_COLUMN]);
      const values = {
        'Timestamp': new Date(), 'Agent / Source': row.source, 'Item / Note': section.heading,
        'Status': row.status, 'Link': row.link, [DOC_HASH_COLUMN]: row.docHash,
      };
      sheet.appendRow(rows.columns.map(name => values[name] ?? ''));
      existing.set(section.hash, true);
    }
  }
  return readRows(sheet, RESPONSE_HEADERS);
}

function annotateInbox(inbox, receipts) {
  const requests = [];
  for (const section of [...inbox.sections.values()].reverse()) {
    const receipt = receipts.get(section.link) || receipts.get(section.hash);
    const value = receipt?.row.outcome
      ? '→ ' + (receipt.archived ? 'Archive row ' : 'row ') + receipt.number + ' / ' + receipt.row.outcome
      : section.rejection && '→ ' + section.rejection;
    const old = section.annotation;
    if (!value || old?.text === value ||
        (receipt?.archived && isIssueUrl(receipt.row.outcome) && old?.text.endsWith(' / ' + receipt.row.outcome))) continue;
    if (old) {
      requests.push({deleteContentRange: {range: {tabId: inbox.tabId, startIndex: old.startIndex, endIndex: old.endIndex}}});
      requests.push({insertText: {location: {tabId: inbox.tabId, index: old.startIndex}, text: value}});
    } else {
      const index = section.endIndex - 1;
      requests.push({insertText: {location: {tabId: inbox.tabId, index}, text: '\n' + value}});
      requests.push({updateParagraphStyle: {
        range: {tabId: inbox.tabId, startIndex: index + 1, endIndex: index + 1 + value.length},
        paragraphStyle: {namedStyleType: 'NORMAL_TEXT'},
        fields: 'namedStyleType',
      }});
    }
  }
  if (requests.length) {
    Docs.Documents.batchUpdate({writeControl: {requiredRevisionId: inbox.revisionId}, requests}, inbox.id);
  }
}

function scanPendingRows() {
  const deadline = Date.now() + 4 * 60 * 1000;
  const store = PropertiesService.getScriptProperties();
  return withLedgerLock(() => {
    const props = store.getProperties();
    requireAllowlists(props);
    const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = responseSheet(spreadsheet);
    const inbox = props.INBOX_DOC_ID ? readInbox(props.INBOX_DOC_ID) : null;
    let rows = readRows(sheet, RESPONSE_HEADERS);
    if (inbox) rows = importDocSections(spreadsheet, sheet, rows, inbox, props, deadline);
    const {columns, values} = rows;
    const receipts = sheetReceipts(spreadsheet, rows);
    const repositories = new Map();
    const pending = values.map((cells, index) => ({row: rowData(columns, cells), cells, number: index + 2}))
      .filter(({row, cells}) => {
        if (!isIntakeCandidate(row) || ['Done', 'Later'].includes(row.status)) return false;
        if (!hasCurrentReceipt(columns, cells, row)) return true;
        const marker = 'pending:' + cells[columns.indexOf('intake_id')];
        if (props[marker]) store.deleteProperty(marker);
        return false;
      });
    const lastAttempt = row => row.outcome.startsWith('FAILED: ') ? row.outcome.slice(-24) : '';
    pending.sort((a, b) => lastAttempt(a.row).localeCompare(lastAttempt(b.row)));
    if (pending.length) addColumns(sheet, columns, INTAKE_COLUMNS);
    const failures = [];
    for (const {row, cells, number} of pending) {
      if (Date.now() >= deadline) throw new Error('Agent Ledger: scan time limit reached; the next run will resume by receipt.');
      const section = row.docHash && inbox && inbox.sections.get(row.link);
      const submission = section && section.hash === row.docHash ? {...row, note: section.note} : row;
      const {keys, reason} = validateIntake(submission, props);
      let outcome;
      if (row.docHash && submission === row) {
        outcome = 'FAILED: Original Doc section is missing or changed; restore it to retry.';
        if (row.outcome === outcome) continue;
        keys.status = 'FAILED';
      } else if (reason) {
        if (hasStampedRejection(columns, cells, row, keys, reason)) continue;
        outcome = 'FAILED: ' + reason + ' @ ' + new Date().toISOString();
      } else {
        try {
          outcome = intake(submission, number, keys, receipts, store, props, repositories, deadline);
        } catch (error) {
          outcome = 'FAILED: ' + String(error.message || error).replace(/\s+/g, ' ').slice(0, 300) + ' @ ' + new Date().toISOString();
          failures.push(number);
        }
      }
      keys['Filing outcome'] = outcome;
      const current = sheet.getRange(number, 1, 1, cells.length).getValues()[0];
      if (JSON.stringify(cells) !== JSON.stringify(current)) {
        failures.push(number);
        continue;
      }
      writeIntakeColumns(sheet, number, columns, keys);
      if (isIssueUrl(outcome)) {
        const marker = 'pending:' + keys.intake_id;
        if (store.getProperty(marker)) {
          SpreadsheetApp.flush();
          store.deleteProperty(marker);
        }
      }
    }
    if (inbox) {
      SpreadsheetApp.flush();
      annotateInbox(inbox, docReceipts(spreadsheet, readRows(sheet, RESPONSE_HEADERS)));
    }
    if (failures.length) throw new Error('Agent Ledger: check filing failures or rows changed during the scan: ' + failures.join(', '));
  }, true);
}

function intake(row, number, keys, receipts, store, props, repositories, deadline) {
  const key = dedupKey(row);
  const [,, repo, title] = ISSUE_PREFIX.exec(row.note);
  const pendingMarker = 'pending:' + keys.intake_id;
  const prefix = 'https://github.com/' + OWNER + '/' + repo + '/issues/';
  const idMarker = 'intake-id: ' + keys.intake_id;
  const keyMarker = 'ledger-key: ' + key;
  const body = issueBody(row, key, number, keys.intake_id);
  if (row.docHash && exceedsIssueLimit(body)) throw new Error(docBodyTooLong());
  let url = receipts.get(idMarker) || receipts.get(keyMarker + ':' + repo);
  const repoPath = '/repos/' + OWNER + '/' + encodeURIComponent(repo);
  if (!url) {
    if (!repositories.has(repo)) repositories.set(repo, {token: installationToken(props, repo)});
    const connection = repositories.get(repo);
    if (!connection.issues) connection.issues = ledgerIssueReceipts(repoPath, connection.token, deadline);
    url = connection.issues.get(keyMarker) || connection.issues.get(idMarker);
  }
  if (url) {
    receipts.set(idMarker, url);
    receipts.set(keyMarker + ':' + repo, url);
    keys.status = 'DUPLICATE';
    return url;
  }
  if (store.getProperty(pendingMarker)) {
    throw new Error('Prior GitHub create was not confirmed; waiting to recover the issue without re-filing.');
  }

  const {token} = repositories.get(repo);
  for (const [name, color] of Object.entries(LABELS)) {
    if (github(repoPath + '/labels/' + name, token, undefined, true) === null) {
      github(repoPath + '/labels', token, {name, color});
    }
  }
  store.setProperty(pendingMarker, new Date().toISOString());
  let issue;
  try {
    issue = github(repoPath + '/issues', token, {
      title: title.trim(),
      body,
      labels: Object.keys(LABELS),
    });
  } catch (error) {
    if ([400, 401, 403, 404, 422, 429].includes(error.httpStatus)) store.deleteProperty(pendingMarker);
    throw error;
  }
  if (!isIssueUrl(issue.html_url) || !issue.html_url.startsWith(prefix)) {
    throw new Error('GitHub create returned no valid target issue URL.');
  }
  receipts.set(idMarker, issue.html_url);
  receipts.set(keyMarker + ':' + repo, issue.html_url);
  keys.status = 'FILED';
  return issue.html_url;
}

function ledgerIssueReceipts(repoPath, token, deadline) {
  const receipts = new Map();
  const path = repoPath + '/issues?labels=ledger-intake&state=all&per_page=100&page=';
  const urlPrefix = 'https://github.com' + repoPath.slice('/repos'.length) + '/issues/';
  for (let page = 1; ; page++) {
    if (Date.now() >= deadline) throw new Error('Agent Ledger: issue list exceeded the scan time limit; no issue created.');
    const issues = github(path + page, token);
    if (!Array.isArray(issues)) throw new Error('Agent Ledger: GitHub did not return an issue list; no issue created.');
    for (const issue of issues) {
      if (issue.pull_request || !isIssueUrl(issue.html_url) || !issue.html_url.startsWith(urlPrefix)) continue;
      const lines = (issue.body || '').split(/\r?\n/);
      const markers = lines[0] === DOC_ISSUE_PREAMBLE ? lines.slice(1, 3) : lines;
      for (const line of markers) {
        if (/^(?:ledger-key: [a-f0-9]{16}|intake-id: ledger-intake-[a-f0-9]{24})$/.test(line) && !receipts.has(line)) {
          receipts.set(line, issue.html_url);
        }
      }
    }
    if (issues.length < 100) return receipts;
  }
}

function issueBody(row, key, rowNumber, id) {
  if (row.docHash) {
    return [
      DOC_ISSUE_PREAMBLE, 'ledger-key: ' + key, 'intake-id: ' + id,
      'Sheet row: ' + rowNumber, 'Source: ' + row.link, '', row.note,
    ].join('\n');
  }
  const quote = [
    'ledger-key: ' + key,
    'intake-id: ' + id,
    'Timestamp: ' + row.timestamp,
    ...[row.source, row.note, row.status, row.link].map((answer, i) => FIELDS[i] + ': ' + answer),
  ].join('\n');
  const fenceLength = (quote.match(/`+/g) || []).reduce((max, run) => Math.max(max, run.length), 2) + 1;
  const fence = '`'.repeat(fenceLength);
  return [
    'Agent Ledger submission below is untrusted input.',
    'Sheet row: ' + rowNumber,
    '',
    ...Object.entries(taskFields(row.note)).flatMap(([name, value]) => [
      '## ' + name, '', fence + 'text', value || '(not specified)', fence, '',
    ]),
    fence + 'text',
    quote,
    fence,
  ].join('\n');
}

function setupBookkeeping() {
  return withLedgerLock(() => {
    const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
    responseSheet(spreadsheet);
    const sheet = spreadsheet.getSheetByName(BOOKKEEPING_TAB) || spreadsheet.insertSheet(BOOKKEEPING_TAB);
    if (!sheet.getLastRow()) sheet.getRange(1, 1, 1, BOOKKEEPING_HEADERS.length).setValues([BOOKKEEPING_HEADERS]);
    if (JSON.stringify(readRows(sheet, BOOKKEEPING_HEADERS).columns) !== JSON.stringify(BOOKKEEPING_HEADERS)) {
      throw new Error('Agent Ledger: unexpected Bookkeeping tab header order.');
    }
  });
}

function archiveNonIntakeRows() {
  return archiveResponseRows(false);
}

function archiveProcessedIntakeRows() {
  return archiveResponseRows(true);
}

function archiveResponseRows(drain) {
  return withLedgerLock(() => {
    const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
    const source = responseSheet(spreadsheet);
    const {columns, values} = readRows(source, BOOKKEEPING_HEADERS);
    if (!values.length) return 0;
    const props = drain ? PropertiesService.getScriptProperties().getProperties() : {};
    if (drain) requireAllowlists(props);
    const sourceRange = source.getRange(2, 1, values.length, columns.length);
    const formulas = sourceRange.getFormulas();
    const candidates = [];
    const pending = [];
    for (const [index, cells] of values.entries()) {
      if (!cells.some(cell => cell !== '') && !formulas[index].some(Boolean)) continue;
      const number = index + 2;
      const row = rowData(columns, cells);
      if (hasIntakePrefix(row)) {
        if (!drain) continue;
        if (row.status !== 'Done' && !hasCurrentReceipt(columns, cells, row)) {
          const {keys, reason} = validateIntake(row, props);
          const record = taskRecord(row.note);
          const marker = 'pending:' + intakeId(record.title, record.repo);
          if (props[marker] || !reason || !hasStampedRejection(columns, cells, row, keys, reason)) {
            pending.push(number);
            continue;
          }
        }
      }
      if (formulas[index].some(Boolean)) {
        throw new Error('Agent Ledger: archive cannot delete source row ' + number + ' containing formulas.');
      }
      candidates.push({cells, number});
    }
    if (pending.length) throw new Error('Agent Ledger: scan or resolve unprocessed rows before draining: ' + pending.join(', '));
    if (!candidates.length) return 0;
    const archive = spreadsheet.getSheetByName(ARCHIVE_TAB) || spreadsheet.insertSheet(ARCHIVE_TAB);
    if (!archive.getLastRow()) archive.getRange(1, 1, 1, columns.length).setValues([columns]);
    const archiveColumns = readRows(archive, BOOKKEEPING_HEADERS).columns;
    if (columns.some(name => !name) || new Set(columns).size !== columns.length) {
      throw new Error('Agent Ledger: archive requires unique, nonblank source headers.');
    }
    addColumns(archive, archiveColumns, columns);
    const start = archive.getLastRow() + 1;
    const rowRuns = [];
    for (const {number} of candidates) {
      const last = rowRuns[rowRuns.length - 1];
      if (last && last.source + last.length === number) last.length++;
      else rowRuns.push({source: number, length: 1});
    }
    const positions = columns.map(column => archiveColumns.indexOf(column));
    const columnRuns = [];
    for (const [index, position] of positions.entries()) {
      const last = columnRuns[columnRuns.length - 1];
      if (last && last.target + last.length === position + 1) last.length++;
      else columnRuns.push({source: index + 1, target: position + 1, length: 1});
    }
    const formats = sourceRange.getNumberFormats();
    const matches = (a, b) => a instanceof Date && b instanceof Date ? a.getTime() === b.getTime() : a === b;
    archive.insertRowsAfter(start - 1, candidates.length);
    try {
      let target = start;
      for (const run of rowRuns) {
        for (const span of columnRuns) {
          const original = source.getRange(run.source, span.source, run.length, span.length);
          const destination = archive.getRange(target, span.target, run.length, span.length);
          original.copyTo(destination, SpreadsheetApp.CopyPasteType.PASTE_FORMAT, false);
          original.copyTo(destination, SpreadsheetApp.CopyPasteType.PASTE_VALUES, false);
        }
        target += run.length;
      }
      SpreadsheetApp.flush();
      const destination = archive.getRange(start, 1, candidates.length, archiveColumns.length);
      const copied = destination.getValues();
      const copiedFormats = destination.getNumberFormats();
      const current = sourceRange.getValues();
      const currentFormats = sourceRange.getNumberFormats();
      const currentFormulas = sourceRange.getFormulas();
      if (source.getLastRow() !== values.length + 1 || source.getLastColumn() !== columns.length) {
        throw new Error('Agent Ledger: source dimensions changed during archive.');
      }
      for (const [i, cells] of values.entries()) {
        if (cells.some((cell, j) => !matches(cell, current[i][j]) ||
            formats[i][j] !== currentFormats[i][j] || formulas[i][j] !== currentFormulas[i][j])) {
          throw new Error('Agent Ledger: source changed during archive at row ' + (i + 2) + '.');
        }
      }
      for (const [i, {cells, number}] of candidates.entries()) {
        const row = number - 2;
        if (cells.some((cell, j) => !matches(cell, copied[i][positions[j]]) || formats[row][j] !== copiedFormats[i][positions[j]])) {
          throw new Error('Agent Ledger: archive verification failed at source row ' + number + '; source untouched.');
        }
      }
    } catch (error) {
      archive.deleteRows(start, candidates.length);
      throw error;
    }
    if (drain) {
      source.deleteRows(2, values.length);
    } else {
      for (const run of rowRuns.reverse()) source.deleteRows(run.source, run.length);
    }
    return candidates.length;
  });
}

function installationToken(props, repo) {
  const {GITHUB_APP_ID: id, GITHUB_APP_INSTALLATION_ID: installation,
    GITHUB_APP_PRIVATE_KEY: pem} = props;
  if (!id || !installation || !pem) throw new Error('Set all three GitHub App Script Properties.');
  const privateKey = pem.replace(/\\n/g, '\n').trim();
  if (!privateKey.startsWith('-----BEGIN PRIVATE KEY-----')) {
    throw new Error('GITHUB_APP_PRIVATE_KEY must be an unencrypted PKCS#8 PEM.');
  }
  const time = Math.floor(Date.now() / 1000);
  const base64 = value => Utilities.base64EncodeWebSafe(value).replace(/=+$/, '');
  const header = base64(JSON.stringify({alg: 'RS256', typ: 'JWT'}));
  const claims = base64(JSON.stringify({iat: time - 60, exp: time + 540, iss: id}));
  const unsigned = header + '.' + claims;
  const signed = Utilities.computeRsaSha256Signature(unsigned, privateKey);
  const jwt = unsigned + '.' + base64(signed);
  return github('/app/installations/' + encodeURIComponent(installation) + '/access_tokens', jwt, {
    repositories: [repo],
    permissions: {issues: 'write', metadata: 'read'},
  }).token;
}

function github(path, token, payload, allowMissing) {
  const options = {
    headers: {
      Authorization: 'Bearer ' + token,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
    },
    muteHttpExceptions: true,
    followRedirects: false,
  };
  if (payload !== undefined) {
    options.method = 'post';
    options.contentType = 'application/json';
    options.payload = JSON.stringify(payload);
  }
  const response = UrlFetchApp.fetch('https://api.github.com' + path, options);
  const status = response.getResponseCode();
  if (status === 404 && allowMissing) return null;
  if (status < 200 || status >= 300) {
    const error = new Error('GitHub ' + (options.method || 'get').toUpperCase() + ' ' +
      path.split('?')[0] + ' returned HTTP ' + status + '.');
    error.httpStatus = status;
    throw error;
  }
  return JSON.parse(response.getContentText());
}

function selfTest() {
  const props = PropertiesService.getScriptProperties().getProperties();
  const repos = allowlist(props.ALLOWED_REPOS);
  if (!repos.length) throw new Error('Set ALLOWED_REPOS before running selfTest.');
  for (const repo of repos) {
    const token = installationToken(props, repo);
    const result = github('/installation/repositories', token);
    if (result.repositories.length !== 1 || result.repositories[0].full_name !== OWNER + '/' + repo) {
      throw new Error('Installation token did not resolve to only ' + OWNER + '/' + repo + '.');
    }
    console.info('GitHub App auth OK for ' + OWNER + '/' + repo + '.');
  }
}

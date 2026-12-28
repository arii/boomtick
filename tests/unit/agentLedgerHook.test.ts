import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { describe, expect, it, vi } from 'vitest';

const source = readFileSync(new URL('../../apps-script/agent-ledger-hook/Code.gs', import.meta.url), 'utf8');
const context = {
  Utilities: {
    DigestAlgorithm: { SHA_256: 'sha256' },
    Charset: { UTF_8: 'utf8' },
    computeDigest: (algorithm: string, text: string, encoding: BufferEncoding) =>
      [...createHash(algorithm).update(text, encoding).digest()].map(byte => byte > 127 ? byte - 256 : byte),
  },
};
const { eligible, dedupKey } = runInNewContext(source + '\n({ eligible, dedupKey });', context) as {
  eligible: (submission: typeof row, config: typeof props) => boolean;
  dedupKey: (submission: typeof row) => string;
};
const props = {
  ALLOWED_SOURCES: 'Instinct, Gemini, Antigravity',
  ALLOWED_REPOS: 'remote-server, boomtick, posture-guard',
};
const row = { source: 'Gemini', note: '[issue] remote-server: Check queue\nProblem: Failed runs look running.\nDone when: Failed runs show failed.\nOut of scope: No new panels.', status: 'Act', link: '' };

describe('Agent Ledger issue eligibility', () => {
  it('accepts explicit opt-in with a blank link or an HTTPS link', () => {
    expect(eligible(row, props)).toBe(true);
    expect(eligible({ ...row, link: 'https://example.com/tasks/1?source=ledger#detail' }, props)).toBe(true);
    expect(eligible({ ...row, note: '[issue] posture-guard: Check posture\nDetails here.' }, props)).toBe(true);
  });

  it('accepts the owner/ prefix form current agents submit', () => {
    expect(eligible({ ...row, note: '[issue] arii/remote-server: Check queue\nProblem: x\nDone when: y\nOut of scope: z' }, props)).toBe(true);
  });

  it.each([
    { status: 'Done' },
    { status: 'Later' },
    { status: 'Needs Okay' },
    { status: 'act' },
    { source: 'gemini' },
    { source: 'unknown' },
    { note: 'Please [issue] remote-server: Check queue' },
    { note: '[issue] other-repo: Check queue' },
    { note: '[issue] evil/remote-server: Check queue' },
    { note: '[issue] remote-server: ' },
    { link: 'http://example.com' },
    { link: 'https:///missing-host' },
    { link: 'https://example.com\ntext' },
  ])('ignores an ineligible row with %j', override => {
    expect(eligible({ ...row, ...override }, props)).toBe(false);
  });

  it('fails closed when the allowlists are not configured', () => {
    expect(eligible(row, { ...props, ALLOWED_SOURCES: '' })).toBe(false);
    expect(eligible(row, { ...props, ALLOWED_REPOS: '' })).toBe(false);
  });
});

describe('Agent Ledger dedup keys', () => {
  it('hashes the exact URL when present regardless of source or note', () => {
    const link = 'https://example.com/tasks/1?query=Two#anchor';
    expect(dedupKey({ ...row, link })).toBe('1ce8edfda043e04c');
    expect(dedupKey({ ...row, source: 'Instinct', note: '[issue] boomtick: New title', link })).toBe('1ce8edfda043e04c');
    expect(dedupKey({ ...row, link: link.replace('Two', 'two') })).toBe('6ba50992c9ba2870');
  });

  it('keeps the key short for links longer than the GitHub query limit', () => {
    expect(dedupKey({ ...row, link: 'https://example.com/' + 'x'.repeat(500) })).toBe('183df24c2ef05ce6');
  });

  it('uses a short SHA-256 digest of source and the full note when the link is blank', () => {
    const note = '[issue] remote-server: Check queue\nRésumé';
    expect(dedupKey({ ...row, note })).toBe('cd9bf9d857de893e');
    expect(dedupKey({ ...row, note, status: 'Done' })).toBe(dedupKey({ ...row, note }));
    expect(dedupKey({ ...row, note, source: 'Instinct' })).not.toBe(dedupKey({ ...row, note }));
    expect(dedupKey(row)).not.toBe(dedupKey({ ...row, note }));
  });
});

describe('Agent Ledger issue listing', () => {
  const key = 'ledger-key: abcdef0123456789';
  function lookup(bodiesByPage: (string | null)[][]) {
    const { ledgerIssueReceipts } = runInNewContext(source + '\n({ ledgerIssueReceipts });', {
      UrlFetchApp: {
        fetch(url: string) {
          const endpoint = new URL(url);
          expect(endpoint.pathname).toBe('/repos/arii/remote-server/issues');
          expect(endpoint.searchParams.get('labels')).toBe('ledger-intake');
          expect(endpoint.searchParams.get('state')).toBe('all');
          const page = Number(endpoint.searchParams.get('page'));
          return {
            getResponseCode: () => 200,
            getContentText: () => JSON.stringify(
              bodiesByPage[page - 1].map(body => ({ body, html_url: 'https://github.com/arii/remote-server/issues/1' })),
            ),
          };
        },
      },
    }) as { ledgerIssueReceipts: (repoPath: string, token: string, deadline: number) => Map<string, string> };
    return ledgerIssueReceipts('/repos/arii/remote-server', 'test-token', Date.now() + 1_000).get(key);
  }

  it('ignores case-insensitive hits and marker substrings', () => {
    expect(lookup([[null, key.toUpperCase(), key + '-extra']])).toBeUndefined();
  });

  it('finds the exact marker on a later page', () => {
    expect(lookup([Array<null>(100).fill(null), ['Details\r\n' + key + '\r\nMore details']])).toBe('https://github.com/arii/remote-server/issues/1');
  });
});

interface HashVector {
  title: string;
  repo: string;
  normalized_title: string;
  normalized_repo: string;
  dedupe_hash: string;
  intake_id: string;
}
const vectors = (JSON.parse(readFileSync(new URL('../fixtures/agent-ledger/intake-hash-vectors.json', import.meta.url), 'utf8')) as {
  vectors: HashVector[];
}).vectors;

describe('Agent Ledger intake hash matches the Python reference vectors', () => {
  const load = () => runInNewContext(source + '\n({ normalize, dedupeHash, intakeId });', { ...context }) as {
    normalize: (value: string) => string;
    dedupeHash: (title: string, repo: string) => string;
    intakeId: (title: string, repo: string) => string;
  };

  it('has vectors covering the tricky inputs', () => {
    expect(vectors.length).toBeGreaterThanOrEqual(20);
  });

  it.each(vectors.map(vector => [JSON.stringify(vector.title), vector] as const))('matches Python for title %s', (_name, vector) => {
    const { normalize, dedupeHash, intakeId } = load();
    expect(normalize(vector.title)).toBe(vector.normalized_title);
    expect(normalize(vector.repo)).toBe(vector.normalized_repo);
    expect(dedupeHash(vector.title, vector.repo)).toBe(vector.dedupe_hash);
    expect(dedupeHash(vector.title, vector.repo)).toMatch(/^[0-9a-f]{64}$/);
    expect(intakeId(vector.title, vector.repo)).toBe(vector.intake_id);
  });
});

describe('Agent Ledger sheet-to-GitHub integration', () => {
  const headers = ['Timestamp', 'Email Address', 'Agent / Source', 'Item / Note', 'Status', 'Link'];
  const issueUrl = 'https://github.com/arii/remote-server/issues/1';
  const complete = (title: string) => row.note.replace('Check queue', title);

  function setup(overrides = {}, lockFree = true, corruptArchive: 'value' | 'format' | null = null) {
    const writeValues = vi.fn();
    function tab(name: string, grid: string[][]) {
      const formats: string[][] = [];
      const sheet = {
        getName: () => name,
        getFormUrl: () => name === 'Form Responses 1' ? 'https://example.com/form' : null,
        getLastColumn: () => grid[0]?.length || 0,
        getLastRow: () => grid.length,
        getMaxColumns: () => 26,
        getMaxRows: () => 1000,
        appendRow: (values: string[]) => grid.push(values),
        insertRowsAfter: (row: number, count: number) => {
          grid.splice(row, 0, ...Array.from({ length: count }, () => []));
          formats.splice(row, 0, ...Array.from({ length: count }, () => []));
        },
        deleteRows: (row: number, count: number) => {
          grid.splice(row - 1, count);
          formats.splice(row - 1, count);
        },
        getRange: (r: number, c: number, nr = 1, nc = 1) => {
          const read = (cells: string[][], empty: string) => Array.from({ length: nr }, (_, i) =>
            Array.from({ length: nc }, (_, j) => cells[r - 1 + i]?.[c - 1 + j] ?? empty));
          const write = (cells: string[][], values: string[][]) => {
            values.forEach((line, i) => {
              cells[r - 1 + i] ??= [];
              line.forEach((value, j) => { cells[r - 1 + i][c - 1 + j] = value; });
            });
          };
          return {
            getSheet: () => sheet,
            getValues: () => read(grid, ''),
            getFormulas: () => read([], ''),
            getNumberFormats: () => read(formats, 'General'),
            setValues: (values: string[][]) => {
              writeValues(name, r, c);
              write(grid, values);
            },
            setNumberFormats: (values: string[][]) => write(formats, values),
            copyTo(destination: { setValues: (values: string[][]) => void; setNumberFormats: (values: string[][]) => void }, type: string) {
              const isFormat = type === 'PASTE_FORMAT';
              const values = isFormat ? read(formats, 'General') : read(grid, '');
              if (corruptArchive === (isFormat ? 'format' : 'value')) values[0][0] = 'corrupt';
              if (isFormat) destination.setNumberFormats(values);
              else if (type === 'PASTE_VALUES') destination.setValues(values);
              else throw new Error('Unexpected paste mode: ' + type);
            },
            clearContent: () => write(grid, Array.from({ length: nr }, () => Array<string>(nc).fill(''))),
          };
        },
      };
      return sheet;
    }
    const grid = [[...headers]];
    const archive = [[...headers, 'intake_id', 'dedupe_hash', 'missing_fields', 'status']];
    const bookkeeping: string[][] = [];
    const sheet = tab('Form Responses 1', grid);
    const sheets = new Map([['Form Responses 1', sheet], ['Archive', tab('Archive', archive)]]);
    const stored = new Map<string, string>();
    const mintToken = vi.fn((_props: unknown, _repo: string) => 'fixture-token');
    const request = vi.fn((path: string, _token: string, _payload?: unknown): unknown => {
      if (path.includes('/issues?')) return [];
      return path.endsWith('/issues') ? { html_url: issueUrl } : {};
    });
    const releaseLock = vi.fn();
    const flush = vi.fn();
    const info = vi.fn();
    const getDoc = vi.fn();
    const updateDoc = vi.fn();
    const api = runInNewContext(source + '\ninstallationToken = mintToken; github = request; ({ onFormSubmit, scanPendingRows, archiveNonIntakeRows, archiveProcessedIntakeRows, setupBookkeeping });', {
      ...context,
      mintToken,
      request,
      console: { info },
      Docs: { Documents: { get: getDoc, batchUpdate: updateDoc } },
      PropertiesService: { getScriptProperties: () => ({
        getProperty: (key: string) => stored.get(key),
        setProperty: (key: string, value: string) => stored.set(key, value),
        deleteProperty: (key: string) => stored.delete(key),
        getProperties: () => ({ ...props, ...overrides }),
      }) },
      LockService: { getScriptLock: () => ({ tryLock: () => lockFree, releaseLock }) },
      SpreadsheetApp: { CopyPasteType: { PASTE_FORMAT: 'PASTE_FORMAT', PASTE_VALUES: 'PASTE_VALUES' }, flush, getActiveSpreadsheet: () => ({
        getSheetByName: (name: string) => sheets.get(name),
        insertSheet: (name: string) => {
          const created = tab(name, bookkeeping);
          sheets.set(name, created);
          return created;
        },
      }) },
    }) as {
      onFormSubmit: (event: object) => string | undefined;
      scanPendingRows: () => string | undefined;
      archiveNonIntakeRows: () => number;
      archiveProcessedIntakeRows: () => number;
      setupBookkeeping: () => void;
    };
    const append = (note: string, status = 'Act', link = '') => grid.push(['2026-12-03', '', row.source, note, status, link]);
    const submit = (note: string) => {
      append(note);
      return api.onFormSubmit({ namedValues: {}, range: sheet.getRange(grid.length, 1) });
    };
    const cells = (number: number) => Object.fromEntries(grid[0].map((name, i) => [name, grid[number - 1][i]]));
    const issues = () => request.mock.calls.filter(([path]) => path.endsWith('/issues'));
    return { ...api, grid, archive, sheet, archiveSheet: sheets.get('Archive')!, bookkeeping, stored, request, releaseLock, flush, info, append, submit, cells, issues, mintToken, writeValues, getDoc, updateDoc };
  }

  function inbox(...sections: { heading: string; body: string; annotation?: string }[]) {
    let index = 1;
    const paragraph = (text: string, headingId?: string) => {
      const startIndex = index;
      index += text.length + 1;
      return {
        startIndex, endIndex: index,
        paragraph: {
          paragraphStyle: { namedStyleType: headingId ? 'HEADING_2' : 'NORMAL_TEXT', headingId },
          elements: [{ textRun: { content: text + '\n' } }],
        },
      };
    };
    return { revisionId: 'revision', tabs: [{
      tabProperties: { tabId: 't.inbox' },
      documentTab: { body: { content: sections.flatMap(({ heading, body, annotation }, i) => [
        paragraph(heading, 'h.' + i), ...(annotation ? [paragraph(annotation)] : []),
        ...body.split('\n').map(line => paragraph(line)),
      ]) } },
    }] };
  }

  it('files the full Doc section, resumes failed annotation from the row receipt, and honors archived intake', () => {
    const h = setup({ INBOX_DOC_ID: 'inbox' });
    const heading = '[issue] arii/remote-server: Doc intake';
    const body = complete('Doc intake').split('\n').slice(1).join('\n') + '\nContext: ' + 'details '.repeat(7000) + '\nVerify: run the fixture.';
    const link = 'https://docs.google.com/document/d/inbox/edit?tab=t.inbox#heading=h.0';
    h.getDoc.mockReturnValue(inbox({ heading, body }));
    h.updateDoc.mockImplementationOnce(() => { throw new Error('Doc revision changed'); });
    expect(() => h.scanPendingRows()).toThrow('Doc revision changed');
    expect(h.cells(2)).toMatchObject({ 'Agent / Source': 'Gemini', 'Item / Note': heading, Link: link, status: 'FILED', 'Filing outcome': issueUrl });
    expect(h.cells(2)['Doc section hash']).toMatch(/^[0-9a-f]{64}$/);
    const payload = h.issues()[0][2] as { body: string };
    expect(payload.body.endsWith(heading + '\n' + body)).toBe(true);
    h.scanPendingRows();
    expect(h.updateDoc).toHaveBeenLastCalledWith(expect.objectContaining({
      writeControl: { requiredRevisionId: 'revision' },
      requests: expect.arrayContaining([expect.objectContaining({
        insertText: { location: { tabId: 't.inbox', index: heading.length + 1 }, text: '\n→ row 2 / ' + issueUrl },
      })]),
    }), 'inbox');
    h.getDoc.mockReturnValue(inbox({ heading, body, annotation: '→ row 2 / ' + issueUrl }));
    expect(h.archiveProcessedIntakeRows()).toBe(1);
    h.scanPendingRows();
    expect(h.grid).toHaveLength(1);
    expect(h.issues()).toHaveLength(1);
    expect(h.updateDoc).toHaveBeenCalledTimes(2);
  });

  it('annotates invalid and oversized Doc sections without creating Sheet rows or GitHub issues', () => {
    const h = setup({ INBOX_DOC_ID: 'inbox' });
    h.getDoc.mockReturnValue(inbox(
      { heading: '[issue] arii/remote-server: Incomplete', body: 'Problem: Missing fields.' },
      { heading: '[issue] arii/remote-server: Oversized', body: 'Problem: ' + 'x'.repeat(65536) + '\nDone when: done\nOut of scope: none' },
    ));
    h.scanPendingRows();
    expect(h.grid).toHaveLength(1);
    expect(h.issues()).toHaveLength(0);
    expect(JSON.stringify(h.updateDoc.mock.calls)).toContain('→ NEEDS_INFO: Missing required task field:');
    expect(JSON.stringify(h.updateDoc.mock.calls)).toContain('→ FAILED: GitHub issue body exceeds 65,536 characters.');
  });

  it('files Form and direct intakes with the expected issue body and no dispatch label', () => {
    const h = setup();
    h.submit(complete('Form intake'));
    h.append(complete('Direct intake'));
    h.scanPendingRows();
    expect(h.issues()).toHaveLength(2);
    const [path, , rawPayload] = h.issues()[1];
    const payload = rawPayload as { title: string; body: string; labels: string[] };
    expect(path).toBe('/repos/arii/remote-server/issues');
    expect(payload.title).toBe('Direct intake');
    expect(payload.labels).toEqual(['ledger-intake', 'insight']);
    for (const text of ['## Problem', 'Failed runs look running.', '## Done when', '## Out of scope', 'No new panels', 'intake-id: ledger-intake-']) {
      expect(payload.body).toContain(text);
    }
    expect(h.cells(3)).toMatchObject({ status: 'FILED', missing_fields: '', 'Filing outcome': issueUrl });
  });

  it('ignores the old watermark and does not refile after insertion, deletion, sorting or resubmission', () => {
    const h = setup();
    h.stored.set('LAST_SCANNED_ROW', '926');
    h.append(row.note);
    h.scanPendingRows();
    h.grid.splice(1, 0, ['2026-12-03', '', row.source, complete('Inserted'), 'Act', '']);
    h.grid.push(h.grid.splice(2, 1)[0]);
    h.append(complete('CHECK  queue') + '\nEdited details.');
    h.scanPendingRows();
    expect(h.issues()).toHaveLength(2);
    expect(h.cells(2).status).toBe('FILED');
    expect(h.cells(3).status).toBe('FILED');
    expect(h.cells(4)).toMatchObject({ status: 'DUPLICATE', 'Filing outcome': issueUrl });
  });

  it('reuses repo tokens, dedupes in the same scan, and writes no permanent properties', () => {
    const h = setup();
    h.append(row.note);
    h.append(complete('Second'));
    h.append(row.note);
    h.scanPendingRows();
    expect(h.mintToken.mock.calls.map(([, repo]) => repo)).toEqual(['remote-server']);
    expect(h.request.mock.calls.filter(([path]) => path.includes('/issues?'))).toHaveLength(1);
    expect(h.issues()).toHaveLength(2);
    expect(h.cells(4)).toMatchObject({ status: 'DUPLICATE', 'Filing outcome': issueUrl });
    expect(h.stored.size).toBe(0);
  });

  it('creates bookkeeping and archives only non-intake rows, recovering a legacy Done receipt after row deletion', () => {
    const h = setup();
    h.setupBookkeeping();
    expect(h.bookkeeping).toEqual([headers]);
    h.append(row.note);
    h.append('claimed by queue run 1');
    h.append('agent report', 'Done');
    h.append('issue filed for ' + dedupKey(row), 'Done', issueUrl);
    h.append('Wait for approval', 'Later');
    expect(h.archiveNonIntakeRows()).toBe(4);
    expect(h.archive.slice(1).map(cells => cells[3])).toEqual([
      'claimed by queue run 1', 'agent report', 'issue filed for ' + dedupKey(row), 'Wait for approval',
    ]);
    expect(h.archiveNonIntakeRows()).toBe(0);
    h.scanPendingRows();
    expect(h.issues()).toHaveLength(0);
    expect(h.cells(2)['Filing outcome']).toBe(issueUrl);
    expect(h.grid).toHaveLength(2);
  });

  it('drains receipt-bearing and rejected rows, removes gaps, and dedupes from Archive alone', () => {
    const h = setup();
    h.append(row.note);
    h.grid.push([]);
    h.append(row.note.replace('No new panels.', ''));
    h.append(complete('Ineligible'), 'Needs Okay');
    h.append(complete('Historical done'), 'Done');
    h.scanPendingRows();
    const expected = h.grid.slice(1).filter(cells => cells.length);
    expect(h.archiveProcessedIntakeRows()).toBe(4);
    expect(h.grid).toHaveLength(1);
    expect(h.archive.slice(1)).toEqual(expected.map(cells => h.archive[0].map((_, i) => cells[i] ?? '')));
    h.request.mockClear();
    h.append(row.note);
    h.scanPendingRows();
    expect(h.cells(2)).toMatchObject({ status: 'DUPLICATE', 'Filing outcome': issueUrl });
    expect(h.request).not.toHaveBeenCalled();
  });

  it('does not drain when an unprocessed or retryable intake remains', () => {
    const h = setup();
    h.append(row.note);
    h.scanPendingRows();
    h.append(complete('Unprocessed'));
    const before = structuredClone(h.grid);
    expect(() => h.archiveProcessedIntakeRows()).toThrow('scan or resolve unprocessed rows before draining: 3');
    expect(h.grid).toEqual(before);
    expect(h.archive).toHaveLength(1);
  });

  it('keeps date-like text and source number formats in a reordered archive', () => {
    const h = setup();
    [h.archive[0][0], h.archive[0][3]] = [h.archive[0][3], h.archive[0][0]];
    h.append('agent report');
    h.grid[1][0] = '11/20/2026 7:33:00';
    h.sheet.getRange(2, 1).setNumberFormats([['@']]);
    h.sheet.getRange(2, 4).setNumberFormats([['0.00']]);
    expect(h.archiveNonIntakeRows()).toBe(1);
    expect(h.archive[1][3]).toBe('11/20/2026 7:33:00');
    expect(h.archiveSheet.getRange(2, 1, 1, 4).getNumberFormats()).toEqual([['0.00', 'General', 'General', '@']]);
  });

  it.each(['value', 'format'] as const)('rolls back every appended row when a copied %s fails verification', field => {
    const h = setup({}, true, field);
    h.archive.push(['existing archive row']);
    h.append('agent report');
    h.append(row.note);
    h.append('second report');
    const original = structuredClone(h.grid);
    expect(() => h.archiveNonIntakeRows()).toThrow('archive verification failed at source row 2');
    expect(h.archive.slice(1)).toEqual([['existing archive row']]);
    expect(h.grid).toEqual(original);
  });

  it('leaves a timestamped failure, continues to other intakes and retries a definite rejection', () => {
    const h = setup();
    h.append(complete('First'));
    h.append(complete('Valid following row'));
    const normal = h.request.getMockImplementation()!;
    h.request.mockImplementation((...args) => {
      if (args[0].endsWith('/issues') && (args[2] as { title: string }).title === 'First') {
        throw Object.assign(new Error('GitHub returned HTTP 422'), { httpStatus: 422 });
      }
      return normal(...args);
    });
    expect(() => h.scanPendingRows()).toThrow('check filing failures');
    expect(h.cells(2)['Filing outcome']).toMatch(/^FAILED: GitHub returned HTTP 422 @ \d{4}-/);
    expect(h.cells(3)['Filing outcome']).toBe(issueUrl);
    h.request.mockImplementation(normal);
    h.scanPendingRows();
    expect(h.cells(2)['Filing outcome']).toBe(issueUrl);
    expect(h.issues()).toHaveLength(3);
  });

  it('recovers an uncertain create without submitting a second POST', () => {
    const h = setup();
    h.append(row.note);
    let createdBody = '';
    let listed = false;
    h.request.mockImplementation((path, _token, payload) => {
      if (path.endsWith('/issues')) {
        createdBody = (payload as { body: string }).body;
        throw Object.assign(new Error('GitHub returned HTTP 500'), { httpStatus: 500 });
      }
      if (path.includes('/issues?')) return listed ? [{ body: createdBody, html_url: issueUrl }] : [];
      return {};
    });
    expect(() => h.scanPendingRows()).toThrow();
    expect(h.cells(2)['Filing outcome']).toContain('FAILED: GitHub returned HTTP 500');
    expect([...h.stored.keys()]).toEqual([expect.stringMatching(/^pending:/)]);
    expect(() => h.scanPendingRows()).toThrow();
    expect(h.cells(2)['Filing outcome']).toContain('waiting to recover');
    listed = true;
    h.scanPendingRows();
    expect(h.cells(2)['Filing outcome']).toBe(issueUrl);
    expect(h.issues()).toHaveLength(1);
    expect(h.stored.size).toBe(0);
  });

  it('keeps the pending marker when GitHub creates the issue but the intake row changes before receipt write-back', () => {
    const h = setup();
    h.append(row.note);
    let body = '';
    h.request.mockImplementation((path, _token, payload) => {
      if (path.endsWith('/issues')) {
        body = (payload as { body: string }).body;
        h.grid[1][3] += '\nMore details';
        return { html_url: issueUrl };
      }
      if (path.includes('/issues?')) return body ? [{ body, html_url: issueUrl }] : [];
      return {};
    });
    expect(() => h.scanPendingRows()).toThrow('rows changed');
    expect([...h.stored.keys()]).toEqual([expect.stringMatching(/^pending:/)]);
    h.scanPendingRows();
    expect(h.cells(2)['Filing outcome']).toBe(issueUrl);
    expect(h.issues()).toHaveLength(1);
    expect(h.stored.size).toBe(0);
  });

  it.each([
    ['Problem', 'Failed runs look running.'],
    ['Done when', 'Failed runs show failed.'],
    ['Out of scope', 'No new panels.'],
  ])('shows missing %s, then files a corrected intake', (field, value) => {
    const h = setup();
    h.append(row.note.replace(value, ' '));
    expect(() => h.scanPendingRows()).not.toThrow();
    expect(h.cells(2)['Filing outcome']).toContain('Missing required task field: ' + field);
    expect(h.cells(2).status).toBe('NEEDS_INFO');
    expect(h.issues()).toHaveLength(0);
    h.grid[1][3] = row.note;
    h.scanPendingRows();
    expect(h.cells(2)['Filing outcome']).toBe(issueUrl);
  });

  it('completes successfully and performs no writes for unchanged stamped rejections', () => {
    const h = setup();
    h.append(row.note.replace('No new panels.', ''));
    h.append(row.note, 'Needs Okay');
    h.scanPendingRows();
    expect(h.cells(2)).toMatchObject({ status: 'NEEDS_INFO' });
    expect(h.cells(3)).toMatchObject({ status: 'FAILED' });
    const original = structuredClone(h.grid);
    h.writeValues.mockClear();
    expect(() => h.scanPendingRows()).not.toThrow();
    expect(h.writeValues).not.toHaveBeenCalled();
    expect(h.issues()).toHaveLength(0);
    expect(h.grid).toEqual(original);
  });

  it('accepts owner-prefixed CRLF entries while fencing embedded Markdown', () => {
    const h = setup();
    h.submit('[issue] arii/remote-server: Owned probe\r\nProblem:\r\nSample' + '\x60'.repeat(3) + '\r\nDone when: d\r\nOut of scope: s');
    expect(h.issues()[0][0]).toBe('/repos/arii/remote-server/issues');
    expect((h.issues()[0][2] as { body: string }).body).toContain('\x60'.repeat(4) + 'text');
  });

  it.each([{ ALLOWED_SOURCES: '' }, { ALLOWED_REPOS: '' }, { ALLOWED_SOURCES: undefined }, { ALLOWED_REPOS: undefined }])('aborts before writing with missing allowlist %j', overrides => {
    const h = setup(overrides);
    h.append(row.note);
    expect(() => h.scanPendingRows()).toThrow('ALLOWED_SOURCES and ALLOWED_REPOS');
    expect(h.grid[0]).toEqual(headers);
    expect(h.issues()).toHaveLength(0);
  });

  it('returns busy quietly on scan/form contention while keeping manual maintenance fail-loud', () => {
    const h = setup({}, false);
    expect(h.submit(row.note)).toBe('busy');
    expect(h.scanPendingRows()).toBe('busy');
    expect(h.info).toHaveBeenCalledTimes(2);
    expect(h.info).toHaveBeenCalledWith('Agent Ledger: another run holds the lock; next scan will retry.');
    expect(() => h.setupBookkeeping()).toThrow('another run holds the lock');
    expect(() => h.archiveNonIntakeRows()).toThrow('another run holds the lock');
    expect(() => h.archiveProcessedIntakeRows()).toThrow('another run holds the lock');
    expect(h.grid[0]).toEqual(headers);
    expect(h.issues()).toHaveLength(0);
    expect(h.flush).not.toHaveBeenCalled();
    expect(h.releaseLock).not.toHaveBeenCalled();
  });
});

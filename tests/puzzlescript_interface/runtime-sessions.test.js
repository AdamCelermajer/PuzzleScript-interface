const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// Never the real puzzlescript_interface/.runtime: the running Docker runtime mounts it.
process.env.PUZZLESCRIPT_RUNTIME_DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'ps-runtime-test-'));
process.env.PUZZLESCRIPT_GAME_HISTORY = '0';
const runtime = require('../../puzzlescript_interface/runtime/server');
const { app, gameSessions, createSessionFromSource, loadGameSourceByName, executeAction, sweepIdleSessions } = runtime;

const quiet = { silent: true, includeRenderedFrame: false };
const MOVES = ['ACTION4', 'ACTION1', 'ACTION3', 'ACTION2', 'ACTION4', 'ACTION5', 'ACTION1', 'ACTION2', 'ACTION3', 'ACTION4'];
const make = (name, level = 0) => createSessionFromSource(loadGameSourceByName(name), level).session;

async function withServer(fn) {
    const server = await new Promise(resolve => {
        const s = app.listen(0, '127.0.0.1', () => resolve(s));
    });
    const base = `http://127.0.0.1:${server.address().port}`;
    const call = async (method, route, body) => {
        const response = await fetch(base + route, {
            method,
            headers: { 'Content-Type': 'application/json' },
            body: body === undefined ? undefined : JSON.stringify(body),
        });
        return { status: response.status, headers: response.headers, body: await response.json() };
    };
    try {
        return await fn(call);
    } finally {
        server.close();
    }
}

async function boards(session, moves) {
    const out = [];
    for (const move of moves) out.push((await executeAction(session, move, quiet)).frame.at(-1));
    return out;
}

for (const name of ['ps_liquid_war_alpha-v1', 'ps_spooky_pumpkin_game-v1']) {
    test(`${name}: an interleaved session sees the same random boards as a lone one`, async () => {
        const lone = make(name);
        const expected = await boards(lone, MOVES);
        assert.ok(lone.rng.seed > 1, 'the game drew random numbers from the session seed');

        const watched = make(name), other = make(name);
        const actual = [];
        for (let i = 0; i < MOVES.length; i++) {
            actual.push((await executeAction(watched, MOVES[i], quiet)).frame.at(-1));
            await executeAction(other, MOVES[(i + 3) % MOVES.length], quiet);
            make(name); // a new session loads a map, which used to reset the shared seed
        }
        assert.deepEqual(actual, expected);
    });
}

test('restore on a random game rebuilds the snapshot board while another session plays', async () => {
    await withServer(async call => {
        const name = 'ps_liquid_war_alpha-v1';
        const { body: start } = await call('POST', '/init', { gameName: name, renderedFrame: false });
        const { body: rival } = await call('POST', '/init', { gameName: name, renderedFrame: false });
        let atSnapshot;
        for (const move of MOVES.slice(0, 4)) {
            atSnapshot = (await call('POST', '/action', { sessionId: start.sessionId, action: move })).body.frame.at(-1);
        }
        const { body: snap } = await call('POST', '/snapshot', { sessionId: start.sessionId });
        for (const move of MOVES) {
            await call('POST', '/action', { sessionId: start.sessionId, action: move });
            await call('POST', '/action', { sessionId: rival.sessionId, action: move });
        }
        const restored = await call('POST', '/restore', { sessionId: start.sessionId, snapshotId: snap.snapshotId });
        assert.equal(restored.status, 200);
        assert.deepEqual(restored.body.frame.at(-1), atSnapshot);
        assert.ok(restored.body.rendered_frame, 'restore renders the PNG once at the end');
    });
});

test('closing a session frees it and its snapshots; idle sessions are swept', async () => {
    await withServer(async call => {
        const { body: start } = await call('POST', '/init', { gameName: 'ps_sokoban_basic-v1', renderedFrame: false });
        assert.equal(start.rendered_frame, null);
        assert.equal((await call('POST', '/session/close', { sessionId: start.sessionId })).body.closed, true);
        assert.equal(gameSessions.has(start.sessionId), false);
        assert.equal((await call('POST', '/action', { sessionId: start.sessionId, action: 'ACTION1' })).status, 404);
        assert.equal((await call('POST', '/session/close', { sessionId: start.sessionId })).body.closed, false);

        const { body: idle } = await call('POST', '/init', { gameName: 'ps_sokoban_basic-v1', renderedFrame: false });
        assert.equal(sweepIdleSessions(Date.now(), 60 * 60 * 1000), 0);
        assert.ok(sweepIdleSessions(Date.now() + 7 * 3600 * 1000, 6 * 3600 * 1000) >= 1);
        assert.equal(gameSessions.has(idle.sessionId), false);
    });
});

test('game names cannot leave games/ and raw scripts are off by default', async () => {
    await withServer(async call => {
        for (const gameName of ['../games/ps_sokoban_basic-v1', '..', 'ps_midas-v1/../ps_sokoban_basic-v1', '..\\runtime']) {
            assert.equal((await call('POST', '/init', { gameName })).status, 400, gameName);
        }
        assert.equal((await call('POST', '/init', { gameName: 'ps_missing-v1' })).status, 404);
        const source = loadGameSourceByName('ps_sokoban_basic-v1');
        assert.equal((await call('POST', '/init', { gameSource: source })).status, 403);
        assert.equal(loadGameSourceByName('../runtime'), null);
    });
});

test('a start index with no playable level after it is a 400', async () => {
    await withServer(async call => {
        // IceCrates ends with a message screen at raw index 12.
        const trailing = await call('POST', '/init', { gameName: 'ps_icecrates-v1', levelIndex: 12 });
        assert.equal(trailing.status, 400);
        assert.match(trailing.body.error, /no playable level/);
        assert.equal((await call('POST', '/init', { gameName: 'ps_icecrates-v1', levelIndex: 11 })).status, 200);
    });
});

test('after the final WIN only RESET reaches the engine', async () => {
    const s = make('ps_icecrates-v1', 11);
    const recording = JSON.parse(fs.readFileSync(path.resolve(__dirname,
        '../../node_modules/puzzlescript/game-solutions/icecrates.json'))).solutions[11].solution;
    const keys = { W: 1, S: 2, A: 3, D: 4, X: 5 };
    let result;
    for (const c of recording) {
        if (!keys[c]) continue;
        result = await executeAction(s, 'ACTION' + keys[c], quiet);
        if (result.state === 'WIN') break;
    }
    assert.equal(result.state, 'WIN');
    const press = s.engine.press, tick = s.engine.tick;
    s.engine.press = s.engine.tick = () => { throw new Error('engine reached after WIN'); };
    for (const action of ['ACTION1', 'ACTION5', 'ACTION7']) {
        const after = await executeAction(s, action, quiet);
        assert.equal(after.state, 'WIN');
        assert.equal(after.levels_completed, s.winLevels);
        assert.deepEqual(after.frame, [result.frame.at(-1)]);
    }
    s.engine.press = press; s.engine.tick = tick;
    assert.equal((await executeAction(s, 'RESET', quiet)).state, 'PLAYING');
});

test('concurrent actions on one session apply in order; a repeated seq is not applied twice', async () => {
    await withServer(async call => {
        const init = { gameName: 'ps_sokoban_basic-v1', renderedFrame: false };
        const { body: a } = await call('POST', '/init', init);
        const { body: b } = await call('POST', '/init', init);
        // Parallel requests may arrive in any order, so they all carry the same move.
        const moves = ['ACTION4', 'ACTION4', 'ACTION4', 'ACTION4', 'ACTION4', 'ACTION4'];
        const parallel = await Promise.all(moves.map(action =>
            call('POST', '/action', { sessionId: a.sessionId, action, renderedFrame: false })));
        let last;
        for (const action of moves) {
            last = await call('POST', '/action', { sessionId: b.sessionId, action, renderedFrame: false });
        }
        assert.deepEqual(parallel.map(r => r.status), moves.map(() => 200));
        assert.equal(parallel.at(-1).headers.get('x-action-seq'), String(moves.length));
        const observed = await call('GET', `/observe?sessionId=${a.sessionId}&renderedFrame=0`);
        assert.equal(observed.body.rendered_frame, null);
        assert.deepEqual(observed.body.frame.at(-1), last.body.frame.at(-1));

        const { body: c } = await call('POST', '/init', init);
        const first = await call('POST', '/action', { sessionId: c.sessionId, action: 'ACTION4', seq: 0 });
        const retry = await call('POST', '/action', { sessionId: c.sessionId, action: 'ACTION4', seq: 0 });
        assert.deepEqual(retry.body, first.body);
        assert.equal(retry.headers.get('x-action-seq'), '1');
        assert.equal(gameSessions.get(c.sessionId).actionCount, 1);
        assert.equal((await call('POST', '/action', { sessionId: c.sessionId, action: 'ACTION1', seq: 0 })).status, 409);
        assert.equal((await call('POST', '/action', { sessionId: c.sessionId, action: 'ACTION1', seq: 3 })).status, 409);
        assert.equal((await call('POST', '/action', { sessionId: c.sessionId, action: 'ACTION1', seq: 1 })).status, 200);
    });
});

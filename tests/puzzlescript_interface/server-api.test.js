const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { RENDER_SCALE } = require('../../puzzlescript_interface/runtime/rendered_frame');

const SERVER_PORT = Number(process.env.PUZZLESCRIPT_TEST_PORT || 3100);
const SERVER_URL = `http://127.0.0.1:${SERVER_PORT}`;
const ROOT = path.join(__dirname, '..', '..');
const SERVER_ENTRY = 'puzzlescript_interface/runtime/server.js';
// Never the real puzzlescript_interface/.runtime: the running Docker runtime mounts it.
const RUNTIME_DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'ps-runtime-test-'));
const HISTORY_PATH = path.join(RUNTIME_DIR, 'game_history.jsonl');

async function waitForServer(url, timeoutMs = 15000) {
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
        try {
            const response = await fetch(url, { method: 'GET' });
            if (response.status === 404 || response.status === 200) {
                return;
            }
        } catch (error) {
            // Keep polling until the server is ready.
        }
        await new Promise(resolve => setTimeout(resolve, 250));
    }
    throw new Error('PuzzleScript server did not start in time');
}

function startServer(extraEnv = {}) {
    return spawn('node', [SERVER_ENTRY], {
        cwd: ROOT,
        env: {
            ...process.env,
            PUZZLESCRIPT_RUNTIME_PORT: String(SERVER_PORT),
            PUZZLESCRIPT_RUNTIME_DIR: RUNTIME_DIR,
            PUZZLESCRIPT_GAME_HISTORY: '0',
            ...extraEnv,
        },
        stdio: 'ignore',
    });
}

test('init counts only playable PuzzleScript levels in win_levels', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);

        const response = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_midas-v1' }),
        });

        assert.equal(response.status, 200);
        const body = await response.json();
        assert.equal(body.win_levels, 15);
        assert.deepEqual(body.available_actions, ['RESET', 'ACTION1', 'ACTION2', 'ACTION3', 'ACTION4', 'ACTION5', 'ACTION7']);
    } finally {
        server.kill();
    }
});

test('init can start directly at a raw reference level index', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);

        const response = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                gameName: 'ps_fire_in_winter-v1',
                levelIndex: 2,
            }),
        });

        assert.equal(response.status, 200);
        const body = await response.json();
        assert.ok(body.frame.at(-1).length > 0);
        assert.equal(body.levels_completed, 0);
    } finally {
        server.kill();
    }
});

test('init and action include real rendered PNG data URLs', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);

        const initResponse = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_sokoban_basic-v1' }),
        });
        const initBody = await initResponse.json();

        assert.equal(initBody.rendered_frame.mime_type, 'image/png');
        assert.match(initBody.rendered_frame.data_url, /^data:image\/png;base64,/);
        // Sokoban sprites are 5x5 pixels.
        assert.equal(initBody.rendered_frame.width, initBody.frame.at(-1)[0].length * 5 * RENDER_SCALE);
        assert.equal(initBody.rendered_frame.height, initBody.frame.at(-1).length * 5 * RENDER_SCALE);
        assert.equal(
            Buffer.from(initBody.rendered_frame.data_url.split(',')[1], 'base64')
                .subarray(1, 4)
                .toString('ascii'),
            'PNG'
        );

        const actionResponse = await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initBody.sessionId, action: 'ACTION4' }),
        });
        const actionBody = await actionResponse.json();

        assert.equal(actionBody.rendered_frame.mime_type, 'image/png');
        assert.match(actionBody.rendered_frame.data_url, /^data:image\/png;base64,/);
    } finally {
        server.kill();
    }
});

test('ACTION7 undoes the previous move', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);

        const initResponse = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_sokoban_basic-v1' }),
        });
        const initBody = await initResponse.json();

        const movedResponse = await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initBody.sessionId, action: 'ACTION4' }),
        });
        const movedBody = await movedResponse.json();

        const undoResponse = await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initBody.sessionId, action: 'ACTION7' }),
        });
        const undoBody = await undoResponse.json();

        assert.notDeepEqual(movedBody.frame.at(-1), initBody.frame.at(-1));
        assert.deepEqual(undoBody.frame.at(-1), initBody.frame.at(-1));
    } finally {
        server.kill();
    }
});

test('compound Sokoban cells render as their compound legend character', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);

        const initResponse = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_sokoban_basic-v1' }),
        });
        const initBody = await initResponse.json();

        const frame = initBody.frame.at(-1);
        assert.equal(initBody.projection.mode, 'visible-cell-v1');
        assert.notEqual(frame[3][1], frame[1][3]);
    } finally {
        server.kill();
    }
});

test('snapshot restores an exact earlier visible state', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);
        const initResponse = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_midas-v1', levelIndex: 8 }),
        });
        const initial = await initResponse.json();
        const snapshotResponse = await fetch(`${SERVER_URL}/snapshot`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initial.sessionId }),
        });
        const snapshot = await snapshotResponse.json();

        await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initial.sessionId, action: 'ACTION4' }),
        });
        const restoreResponse = await fetch(`${SERVER_URL}/restore`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sessionId: initial.sessionId,
                snapshotId: snapshot.snapshotId,
            }),
        });
        const restored = await restoreResponse.json();

        assert.deepEqual(restored.frame.at(-1), initial.frame.at(-1));
    } finally {
        server.kill();
    }
});

test('Midas exposes distinct rendered player states without object names', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);
        const initResponse = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_midas-v1' }),
        });
        const initBody = await initResponse.json();
        const grounded = initBody.frame.at(-1)[3][2];

        const jumpResponse = await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initBody.sessionId, action: 'ACTION1' }),
        });
        const jumpBody = await jumpResponse.json();
        const jumping = jumpBody.frame.at(-1)[2][2];

        assert.notEqual(jumping, grounded);
        assert.equal(jumpBody.projection.compressed, false);
        assert.equal(jumpBody.projection.mode, 'visible-cell-v1');
        assert.ok(jumpBody.projection.patterns[jumping]);
        assert.ok(Object.values(jumpBody.legend).every(name=>name.startsWith('Visible texture')));
    } finally {
        server.kill();
    }
});

test('RESET returns the updated board immediately', async () => {
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);

        const initResponse = await fetch(`${SERVER_URL}/init`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gameName: 'ps_sokoban_basic-v1' }),
        });
        const initBody = await initResponse.json();

        const movedResponse = await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initBody.sessionId, action: 'ACTION4' }),
        });
        const movedBody = await movedResponse.json();

        const resetResponse = await fetch(`${SERVER_URL}/action`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: initBody.sessionId, action: 'RESET' }),
        });
        const resetBody = await resetResponse.json();

        assert.notDeepEqual(movedBody.frame.at(-1), initBody.frame.at(-1));
        assert.notDeepEqual(resetBody.frame.at(-1), movedBody.frame.at(-1));
        assert.deepEqual(resetBody.frame.at(-1), initBody.frame.at(-1));
    } finally {
        server.kill();
    }
});

async function initSokoban() {
    return fetch(`${SERVER_URL}/init`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ gameName: 'ps_sokoban_basic-v1' }),
    });
}

test('history is off by default', async () => {
    fs.rmSync(HISTORY_PATH, { force: true });
    const server = startServer();

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);
        assert.equal((await initSokoban()).status, 200);
        assert.equal(fs.existsSync(HISTORY_PATH), false);
    } finally {
        server.kill();
    }
});

test('PUZZLESCRIPT_GAME_HISTORY=1 writes history under PUZZLESCRIPT_RUNTIME_DIR', async () => {
    fs.rmSync(HISTORY_PATH, { force: true });
    const server = startServer({ PUZZLESCRIPT_GAME_HISTORY: '1' });

    try {
        await waitForServer(`${SERVER_URL}/observe?sessionId=missing`);
        assert.equal((await initSokoban()).status, 200);
        assert.equal(fs.existsSync(HISTORY_PATH), true);
    } finally {
        server.kill();
    }
});

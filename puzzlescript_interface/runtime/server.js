const fs = require('fs');
const express = require('express');
const { Parser, GameEngine, INPUT_BUTTON, EmptyGameEngineHandler } = require('puzzlescript');
const path = require('path');
const {
    buildArcProjectionSpec,
    projectRawGrid,
    countPlayableLevels,
    countCompletedPlayableLevels,
    playableLevelIndex,
} = require('./arc_projection');
const { renderSessionFrame, renderSessionVisualGrid, visibleScene } = require('./rendered_frame');
const psUtil = require('puzzlescript/lib/util');

const GRID_ENCODING = process.env.PUZZLESCRIPT_GRID_ENCODING || 'visible-cell-v1';
if (!['visible-cell-v1', 'visible-cell-hex-v2'].includes(GRID_ENCODING)) {
    throw new Error('Unsupported PUZZLESCRIPT_GRID_ENCODING: ' + GRID_ENCODING);
}
const app = express();
const port = Number(process.env.PUZZLESCRIPT_RUNTIME_PORT || process.env.PORT || 3543);
// Loopback unless told otherwise; the Docker image sets PUZZLESCRIPT_RUNTIME_HOST=0.0.0.0.
const host = process.env.PUZZLESCRIPT_RUNTIME_HOST || '127.0.0.1';
const gamesDir = path.resolve(__dirname, '..', 'games');
const runtimeDir = process.env.PUZZLESCRIPT_RUNTIME_DIR || path.join(__dirname, '..', '.runtime');
const historyPath = path.join(runtimeDir, 'game_history.jsonl');
// Off by default: the history file grew without bound and was written synchronously on every action.
const HISTORY_ENABLED = process.env.PUZZLESCRIPT_GAME_HISTORY === '1';
const CONSOLE_BOARD = process.env.PUZZLESCRIPT_CONSOLE_BOARD === '1';
// Raw game scripts in /init run arbitrary source in this process; only catalog names by default.
const ALLOW_GAME_SOURCE = process.env.PUZZLESCRIPT_ALLOW_GAME_SOURCE === '1';
// Idle sessions are freed after this long; 0, a negative or a non-numeric value turns the sweep off.
const SESSION_TTL_HOURS = Number(process.env.PUZZLESCRIPT_SESSION_TTL_HOURS ?? 24);
const SESSION_TTL_MS = SESSION_TTL_HOURS > 0 ? SESSION_TTL_HOURS * 3600 * 1000 : 0;
const GAME_NAME_RE = /^[a-zA-Z0-9_.-]+$/;
// Starts with "Session not found", which the ARC service matches to drop its guid binding.
const SESSION_NOT_FOUND = 'Session not found (closed, or idle longer than PUZZLESCRIPT_SESSION_TTL_HOURS)';

app.use(express.json({ limit: ALLOW_GAME_SOURCE ? '50mb' : '1mb' }));

const gameSessions = new Map();

// The engine keeps one module-global random seed (lib/util.js) and resets it on every map load, so
// sessions sharing this process drew from one sequence and random games diverged when another session
// ran. The engine looks both functions up on the module at call time, so they are replaced by versions
// that read the active session's seed, with the library's own formula: a lone session sees the same
// random choices as before. Every engine call for a session runs after useSessionRng(session).
const defaultRng = { seed: 1 };
let activeRng = defaultRng;
function nextRandom(maxNonInclusive) {
    const x = Math.sin(activeRng.seed++) * 10000;
    return Math.round((x - Math.floor(x)) * (maxNonInclusive - 1));
}
function resetRandomSeed() {
    activeRng.seed = 1;
}
psUtil.nextRandom = nextRandom;
psUtil.resetRandomSeed = resetRandomSeed;
psUtil.getRandomSeed = () => activeRng.seed;
if (psUtil.nextRandom !== nextRandom || psUtil.resetRandomSeed !== resetRandomSeed) {
    throw new Error('Could not install per-session random seeds into puzzlescript/lib/util');
}
function useSessionRng(session) {
    activeRng = session ? session.rng : defaultRng;
}

class HttpError extends Error {
    constructor(status, message) {
        super(message);
        this.status = status;
    }
}

// One promise chain per session: requests for the same session run one after another.
function runExclusive(session, fn) {
    const run = session.queue.then(fn, fn);
    session.queue = run.catch(() => {});
    return run;
}

function getSession(sessionId) {
    const session = gameSessions.get(sessionId);
    if (session) session.lastUsed = Date.now();
    return session;
}

function sweepIdleSessions(now = Date.now(), ttlMs = SESSION_TTL_MS) {
    let removed = 0;
    for (const [id, session] of gameSessions) {
        if (now - session.lastUsed > ttlMs) {
            gameSessions.delete(id);
            removed++;
        }
    }
    return removed;
}

app.get('/health', (_req, res) => {
    res.json({ ok: true, service: 'puzzlescript-runtime' });
});

function getAvailableActions(gameData) {
    const actions = ["RESET", "ACTION1", "ACTION2", "ACTION3", "ACTION4"];
    if (!gameData?.metadata?.noAction) {
        actions.push("ACTION5");
    }
    if (!gameData?.metadata?.noUndo) {
        actions.push("ACTION7");
    }
    return actions;
}

// Logging Helper
function logHistory(sessionId, level, action, board, boardJSON) {
    if (!HISTORY_ENABLED) return;
    try {
        fs.mkdirSync(runtimeDir, { recursive: true });
        const entry = JSON.stringify({
            timestamp: new Date().toISOString(),
            sessionId,
            level,
            action,
            board,
            boardJSON
        });
        fs.appendFileSync(historyPath, entry + '\n');
    } catch (e) {
        console.error("Logging failed:", e.message);
    }
}

function formatSideBySide(asciiStr, intGrid) {
    if (!intGrid || intGrid.length === 0) return asciiStr;
    const asciiLines = asciiStr.trim().split('\n');
    const maxLen = Math.max(...asciiLines.map(l => l.length));
    
    let out = [];
    for (let i = 0; i < Math.max(asciiLines.length, intGrid.length); i++) {
        let left = asciiLines[i] || "";
        let right = intGrid[i] ? JSON.stringify(intGrid[i]) : "";
        out.push(left.padEnd(maxLen + 4, ' ') + right);
    }
    return out.join('\n');
}

class SessionHandler extends EmptyGameEngineHandler {
    constructor() {
        super();
        this.messages = [];
        this.won = false;
        this.currentLevel = 0;
        this.currentMessage = null; // Store active level message
    }

    onMessage(msg) {
        // console.log("Message:", msg);
        this.messages.push(msg);
    }

    onWin() {
        // console.log("Game Won!");
        this.won = true;
    }

    onLevelLoad(num, size) {
        this.currentLevel = num;
        // console.log("Level loaded:", num);
        this.won = false;
        this.currentMessage = null; // Clear message on load
    }

    onLevelChange(num, cells, message) {
        this.currentLevel = num;
        if (message) {
            this.currentMessage = message; // Set message if present
        } else {
            this.currentMessage = null;
        }
    }
}

class Session {
    constructor(id, gameData, levelIndex = 0) {
        this.id = id;
        this.gameData = gameData;
        this.rng = { seed: 1 };
        this.queue = Promise.resolve();
        this.lastUsed = Date.now();
        this.snapshots = new Map();
        this.actionCount = 0;
        this.lastAction = null;
        useSessionRng(this);
        this.handler = new SessionHandler();
        this.engine = new GameEngine(gameData, this.handler);
        this.renderList = this.buildRenderList(gameData);
        this.winLevels = countPlayableLevels(gameData.levels || []);
        this.availableActions = getAvailableActions(gameData);
        this.visualSignatureToInt = new Map();
        this.visualSignatureOverflow = new Set();
        this.visualColorToInt = new Map();
        this.visualPatterns = {};
        this.levelActionHistory = [];
        this.buildIntMapping();
        // Start directly
        // The seed stays active afterwards, so scripts that drive session.engine directly use it too.
        this.engine.setLevel(levelIndex);
        this.skipMessageLevels();
    }

    skipMessageLevels() {
        const levels = this.gameData.levels;
        while (levels[this.engine.currentLevelNum]?.type !== 'LEVEL_MAP') {
            if (!levels[this.engine.currentLevelNum]) throw new Error('Level index is out of range.');
            if (this.engine.currentLevelNum === levels.length - 1) {
                // Keep the last solved board visible at the terminal boundary.
                this.handler.won = true;
                return;
            }
            this.engine.setLevel(this.engine.currentLevelNum + 1);
        }
        this.lastPlayableLevelIndex = this.engine.currentLevelNum;
    }

    completedLevels() {
        return this.handler.won ? this.winLevels : countCompletedPlayableLevels(
            this.gameData.levels || [], this.engine.currentLevelNum
        );
    }

    buildRenderList(gameData) {
        // Collect single-char legend entries
        // gameData.legends is an array, not a map
        const list = [];
        if (Array.isArray(gameData.legends)) {
            for (const tile of gameData.legends) {
                const key = tile.spriteNameOrLevelChar;
                if (key && key.length === 1) {
                    list.push({ key, tile });
                }
            }
        } else {
            // Fallback if structure changes
            for (const [key, tile] of Object.entries(gameData.legends || {})) {
                if (key.length === 1) list.push({ key, tile });
            }
        }

        // Sort priority: AND > Simple > OR
        // Also respect Z-order? To render the "topmost" matching thing?
        // GameLegendTile doesn't easily expose "primary sprite".
        // Let's stick to type priority for now.
        list.sort((a, b) => {
            const aIsOr = a.tile.isOr();
            const bIsOr = b.tile.isOr();
            // We can check if it's an AND tile by checking class name or behavior, 
            // but isOr() returns false for both Simple and And.
            // We can check equality.

            // Heuristic: specific matches (AND / Simple) should come before broad (OR)
            if (aIsOr && !bIsOr) return 1;
            if (!aIsOr && bIsOr) return -1;

            const aSpriteCount = a.tile.getSprites().length;
            const bSpriteCount = b.tile.getSprites().length;
            if (aSpriteCount !== bSpriteCount) {
                return bSpriteCount - aSpriteCount;
            }

            return 0; // maintain relative order
        });

        // Further refinement: If both are Simple/And, maybe prioritize those covering Top layers?
        // We'll leave that for now.
        return list;
    }

    render() {
        // The engine might be in a message state or simple level state
        let cells = null;
        try {
            cells = this.engine.getCurrentLevelCells();
        } catch (e) {
            // Check if we have a pending message
            if (this.handler.currentMessage) {
                return `MESSAGE:\n\n   ${this.handler.currentMessage}\n\n(Press ACTION to continue)`;
            }
            return "Loading... (or Error: " + e.message + ")";
        }

        if (!cells || cells.length === 0) return "Message/Empty Level";

        const height = cells.length;
        const width = cells[0].length;

        let output = '';

        for (let y = 0; y < height; y++) {
            let line = '';
            for (let x = 0; x < width; x++) {
                const cell = cells[y][x];
                let bestChar = '.'; // default

                // Stack scanning approach:
                // Look at sprites from Top (0) to Bottom.
                // The first one that has a Legend mapping wins.
                // If a Top-level object has NO mapping, we should probably show it as '?'
                // so it doesn't become invisible (like FogOfWar).

                const cellSprites = cell.getSprites(); // [Top, ..., Bottom]

                let found = false;
                for (const sprite of cellSprites) {
                    // Find a legend definition that:
                    // 1. Includes this sprite (so it represents this layer)
                    // 2. actually matches the current cell state (respects AND/OR rules)

                    const match = this.renderList.find(entry => {
                        // Optimization: Check inclusion first
                        const s = entry.tile.getSprites();
                        if (!s.includes(sprite)) return false;

                        // Validation: Check full match logic
                        // We avoid calling matchesCell directly because of "Unreachable code" bug in lib
                        // if (entry.tile.matchesCell) { return entry.tile.matchesCell(cell); } 

                        const isOr = entry.tile.isOr ? entry.tile.isOr() : false;
                        const present = cell.getSprites();

                        if (isOr) {
                            return s.some(es => present.includes(es));
                        } else {
                            return s.every(es => present.includes(es));
                        }
                    });

                    if (match) {
                        bestChar = match.key;
                        found = true;
                        break;
                    } else {
                        // Fallback logic
                        if (sprite === cellSprites[0] && sprite.getName().toLowerCase() !== 'background') {
                            const name = sprite.getName().toLowerCase();
                            // Heuristic: If it has no legend, but it's a "spawn" marker, keep it invisible.
                            if (name.includes('spawn')) {
                                break; // Transparent
                            }

                            // Otherwise, show it as its first letter (e.g. Crate1 -> C)
                            bestChar = sprite.getName().charAt(0).toUpperCase();
                            found = true;
                            break;
                        }
                    }
                }

                if (!found) {
                    // Fallback check: maybe an OR mapping matches the combination?
                    // (Leaving as '.' for now as simple fallback)
                }

                line += bestChar;
            }
            output += line + '\n';
        }
        return output;
    }


    getDisplayLegend() {
        const displayLegend = {};
        const data = this.gameData;
        if (Array.isArray(data.legends)) {
            for (const v of data.legends) {
                const k = v.spriteNameOrLevelChar;
                if (k && k.length === 1) {
                    try {
                        const sprites = v.getSprites();
                        displayLegend[k] = sprites.map(s => s.getName()).join(' + ');
                    } catch (e) {
                        displayLegend[k] = v.getName ? v.getName() : "Object";
                    }
                }
            }
        } else {
            for (const [k, v] of Object.entries(data.legends || {})) {
                if (k.length === 1) displayLegend[k] = v.getName ? v.getName() : "Object";
            }
        }
        return displayLegend;
    }


    buildIntMapping() {
        // ASCII/debug rendering is separate from the agent-facing visual grid.
        this.charToInt = buildArcProjectionSpec(this.gameData).charToInt;
        const legacy = GRID_ENCODING === 'visible-cell-hex-v2';
        this.projectionCompression = {
            mode: GRID_ENCODING, compressed: false, overflow_count: 0,
            cell_encoding: legacy
                ? {shape: [2, 2], radix: 16, order: 'row-major-msb-first'}
                : {shape: [1, 1]},
            max_combinations: 65536,
            pattern_format: 'rgba', patterns: this.visualPatterns,
            message_policy: 'skip-without-action',
        };
        this.intToName = legacy
            ? Object.fromEntries(Array.from({length: 16}, (_, i) => [i, `Hex digit ${i.toString(16)}`]))
            : {};
    }

    getCellChar(cell) {
        let bestChar = '.';
        const cellSprites = cell.getSprites();
        let found = false;
        for (const sprite of cellSprites) {
            const match = this.renderList.find(entry => {
                const s = entry.tile.getSprites();
                if (!s.includes(sprite)) return false;
                const isOr = entry.tile.isOr ? entry.tile.isOr() : false;
                const present = cell.getSprites();
                if (isOr) { return s.some(es => present.includes(es)); }
                else { return s.every(es => present.includes(es)); }
            });
            if (match) { bestChar = match.key; found = true; break; }
            else {
                if (sprite === cellSprites[0] && sprite.getName().toLowerCase() !== 'background') {
                    const name = sprite.getName().toLowerCase();
                    if (name.includes('spawn')) break;
                    bestChar = sprite.getName().charAt(0).toUpperCase();
                    found = true;
                    break;
                }
            }
        }
        return bestChar;
    }

    renderRawGrid() {
        let cells = null;
        try { cells = this.engine.getCurrentLevelCells(); } catch(e) { return null; }
        if (!cells || cells.length === 0) return null;
        const height = cells.length;
        const width = cells[0].length;
        const grid = [];
        for (let y = 0; y < height; y++) {
            const row = [];
            for (let x = 0; x < width; x++) {
                row.push(this.getCellChar(cells[y][x]));
            }
            grid.push(row);
        }
        return grid;
    }

    renderIntGrid() {
        return renderSessionVisualGrid(this);
    }

    renderJSON() {
        let cells = null;
        try {
            cells = this.engine.getCurrentLevelCells();
        } catch (e) {
            return [];
        }

        if (!cells || cells.length === 0) return [];

        const height = cells.length;
        const width = cells[0].length;
        const result = [];

        for (let y = 0; y < height; y++) {
            for (let x = 0; x < width; x++) {
                const cell = cells[y][x];
                const cellSprites = cell.getSprites();
                const content = cellSprites.map(s => s.getName());
                result.push({ x, y, content });
            }
        }
        return result;
    }
}

function newId(prefix) {
    return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function isValidGameName(gameName) {
    return typeof gameName === 'string' && GAME_NAME_RE.test(gameName) && gameName !== '.' && gameName !== '..';
}

function loadGameSourceByName(gameName) {
    if (!isValidGameName(gameName)) return null;
    const gamePath = path.resolve(gamesDir, gameName, 'script.txt');
    if (path.dirname(path.dirname(gamePath)) !== gamesDir || !fs.existsSync(gamePath)) {
        return null;
    }
    return fs.readFileSync(gamePath, 'utf8');
}

class LevelRangeError extends Error {}

// `level` (1-based, playable levels only) takes precedence over the raw `levelIndex`, which counts message screens.
function createSessionFromSource(gameSource, levelIndex = 0, level = null) {
    const normalizedSource = gameSource.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    const { data } = Parser.parse(normalizedSource);
    const levels = data.levels || [];
    if (level !== null) {
        levelIndex = playableLevelIndex(levels, level);
        if (levelIndex < 0) {
            throw new LevelRangeError(`level must be between 1 and ${countPlayableLevels(levels)}, not ${level}.`);
        }
    } else if (levelIndex >= levels.length) {
        throw new LevelRangeError(`levelIndex must be below ${levels.length}, not ${levelIndex}.`);
    } else if (!levels.slice(levelIndex).some(item => item.type === 'LEVEL_MAP')) {
        // A trailing message screen would otherwise open as an already won game.
        throw new LevelRangeError(`levelIndex ${levelIndex} has no playable level at or after it.`);
    }
    const sessionId = newId("ps");
    const session = new Session(sessionId, data, levelIndex);
    gameSessions.set(sessionId, session);
    return { sessionId, session, data };
}

function mapActionToButton(action) {
    const a = String(action || "").toLowerCase();
    if (a === 'action1' || a === 'up' || a === 'w' || a === '1') return INPUT_BUTTON.UP;
    if (a === 'action2' || a === 'down' || a === 's' || a === '2') return INPUT_BUTTON.DOWN;
    if (a === 'action3' || a === 'left' || a === 'a' || a === '3') return INPUT_BUTTON.LEFT;
    if (a === 'action4' || a === 'right' || a === 'd' || a === '4') return INPUT_BUTTON.RIGHT;
    if (a === 'action5' || a === ' ' || a === 'action' || a === 'x' || a === '5') return INPUT_BUTTON.ACTION;
    if (a === 'reset' || a === 'r') return INPUT_BUTTON.RESTART;
    if (a === 'z' || a === 'undo' || a === 'action7' || a === '7') return INPUT_BUTTON.UNDO;
    return null;
}

// `captureFrames`: true returns every intermediate grid; 'camera' renders nothing but still moves the
// viewport at the same points (zoomscreen panning depends on the path, so silent replays need it);
// false returns only the final grid.
async function executeAction(session, action, {
    silent = false,
    captureFrames = true,
    includeRenderedFrame = true,
} = {}) {
    const dir = mapActionToButton(action);
    if (session.handler.won && dir !== INPUT_BUTTON.RESTART) {
        // The game is over: only RESET reaches the engine.
        return {
            frame: captureFrames === 'camera' ? null : [session.renderIntGrid()],
            rendered_frame: includeRenderedFrame ? renderSessionFrame(session) : null,
            state: "WIN",
            levels_completed: session.completedLevels(),
            message: "YOU WIN THE GAME!"
        };
    }
    useSessionRng(session);
    return applyAction(session, action, dir, { silent, captureFrames, includeRenderedFrame });
}

async function applyAction(session, action, dir, { silent, captureFrames, includeRenderedFrame }) {
    const startingLevel = session.engine.currentLevelNum;
    const framesList = [];
    const capture = () => {
        if (captureFrames === 'camera') visibleScene(session);
        else if (captureFrames) framesList.push(session.renderIntGrid());
    };
    try {
        capture();
    } catch (e) {
        // A board that cannot be rendered (e.g. a ragged map) must not block RESET; later renders still report it.
        if (dir !== INPUT_BUTTON.RESTART) throw e;
    }
    let message = "";
    let arcState = "PLAYING";
    let againTruncated = false;

    if (dir) {
        session.handler.messages = [];
        if (dir === INPUT_BUTTON.RESTART) {
            session.engine.setLevel(session.lastPlayableLevelIndex ?? session.engine.currentLevelNum);
            session.pixelUI = null;
            session.skipMessageLevels();
            session.levelActionHistory = [];
            capture();
        } else {
            session.engine.press(dir);
            let ticks = 0;
            const maxTicks = 50;
            do {
                useSessionRng(session);
                const tickResult = await session.engine.tick();
                useSessionRng(session);
                session.skipMessageLevels();
                capture();
                if (tickResult.didWinGame) {
                    message = "YOU WIN!";
                    arcState = "WIN";
                    break;
                }
                if (tickResult.didLevelChange && !tickResult.didWinGame) {
                    message = "Level Complete";
                    break;
                }
                ticks++;
            } while (session.engine.hasAgain() && ticks < maxTicks);
            againTruncated = ticks >= maxTicks && session.engine.hasAgain();
        }
    }

    if (dir && dir !== INPUT_BUTTON.RESTART) {
        if (session.engine.currentLevelNum !== startingLevel && !session.handler.won) {
            session.levelActionHistory = [];
        } else {
            session.levelActionHistory.push(String(action));
        }
    }

    if (session.handler.messages.length > 0) {
        message = session.handler.messages.join(' | ');
    }

    if (session.handler.won) {
        message = "YOU WIN THE GAME!";
        arcState = "WIN";
    }

    const currentLevelInfo = session.engine.currentLevelNum + 1;
    const levelsCompleted = session.completedLevels();
    if (!silent && (HISTORY_ENABLED || CONSOLE_BOARD)) {
        const boardRender = session.render();
        logHistory(session.id, currentLevelInfo, String(action || ""), boardRender, session.renderJSON());
        if (CONSOLE_BOARD) {
            console.log(`Action: ${String(action || "").toUpperCase()}`);
            if (message) console.log(`📢 ${message}`);
            console.log(`Level ${currentLevelInfo}`);
            console.log(formatSideBySide(boardRender, session.renderIntGrid()));
            console.log('='.repeat(40));
        }
    }

    const result = {
        frame: captureFrames === true ? framesList : (captureFrames ? null : [session.renderIntGrid()]),
        rendered_frame: includeRenderedFrame ? renderSessionFrame(session) : null,
        state: arcState,
        levels_completed: levelsCompleted,
        message
    };
    // The tick loop stops an AGAIN chain after 50 ticks; say so instead of silently returning a mid-chain board.
    if (againTruncated) result.again_truncated = true;
    return result;
}

// `renderedFrame: false` (body) or `renderedFrame=0` (query) skips the PNG for callers that do not use it.
function wantsRenderedFrame(value) {
    return !(value === false || value === 0 || value === '0' || value === 'false');
}

function sendError(res, e) {
    if (e instanceof HttpError) return res.status(e.status).json({ error: e.message });
    if (e instanceof LevelRangeError) return res.status(400).json({ error: e.message });
    console.error(e);
    return res.status(500).json({ error: e.message });
}

function observation(session, includeRenderedFrame) {
    return {
        frame: [session.renderIntGrid()],
        rendered_frame: includeRenderedFrame ? renderSessionFrame(session) : null,
        state: session.handler.won ? 'WIN' : 'PLAYING',
        levels_completed: session.completedLevels(),
        legend: session.intToName,
        projection: session.projectionCompression,
        win_levels: session.winLevels,
        available_actions: session.availableActions,
    };
}

app.post('/init', (req, res) => {
    try {
        let { gameSource, gameName, levelIndex = 0, level = null, renderedFrame } = req.body;
        if (gameName) {
            if (!isValidGameName(gameName)) {
                return res.status(400).json({ error: "gameName may only contain letters, digits, '_', '.' and '-'." });
            }
            gameSource = loadGameSourceByName(gameName);
            if (!gameSource) {
                return res.status(404).json({ error: `Game "${gameName}" not found.` });
            }
        } else if (gameSource && !ALLOW_GAME_SOURCE) {
            return res.status(403).json({ error: "gameSource is disabled; set PUZZLESCRIPT_ALLOW_GAME_SOURCE=1 to allow raw scripts." });
        }
        if (!gameSource || typeof gameSource !== 'string') {
            return res.status(400).json({ error: "No gameSource or gameName provided." });
        }

        if (!Number.isInteger(levelIndex) || levelIndex < 0) {
            return res.status(400).json({ error: "levelIndex must be a non-negative integer." });
        }
        if (level !== null && (!Number.isInteger(level) || level < 1)) {
            return res.status(400).json({ error: "level must be a positive integer." });
        }
        const { sessionId, session } = createSessionFromSource(gameSource, levelIndex, level);
        if (HISTORY_ENABLED || CONSOLE_BOARD) {
            const boardRender = session.render();
            logHistory(sessionId, session.engine.currentLevelNum + 1, "INIT", boardRender, session.renderJSON());
            if (CONSOLE_BOARD) {
                console.log(`Game Initialized: ${gameName || 'custom-source'}`);
                console.log(formatSideBySide(boardRender, session.renderIntGrid()));
                console.log('='.repeat(40));
            }
        }

        let payload;
        try {
            payload = observation(session, wantsRenderedFrame(renderedFrame));
        } catch (e) {
            gameSessions.delete(sessionId); // an unrenderable start board leaves no orphan session
            throw e;
        }
        res.set('X-Action-Seq', '0'); // tells clients this runtime understands `seq` on /action
        res.json({ sessionId, ...payload });
    } catch (e) {
        sendError(res, e);
    }
});

// `seq` (optional) is the number of actions this session has applied before this one. A repeat of the
// last applied seq with the same action returns the stored response without touching the engine, so a
// client may retry after a timeout; any other mismatch is a 409. X-Action-Seq reports the new count.
app.post('/action', async (req, res) => {
    try {
        const { sessionId, action, seq = null, renderedFrame } = req.body;
        const session = getSession(sessionId);
        if (!session) return res.status(404).json({ error: SESSION_NOT_FOUND });
        if (seq !== null && (!Number.isInteger(seq) || seq < 0)) {
            return res.status(400).json({ error: "seq must be a non-negative integer." });
        }
        const payload = await runExclusive(session, async () => {
            if (seq !== null) {
                const last = session.lastAction;
                if (last && seq === session.actionCount - 1 && last.action === String(action)) {
                    return last.payload;
                }
                if (seq !== session.actionCount) {
                    throw new HttpError(409, `seq ${seq} does not match the session's next action ${session.actionCount}. `
                        + 'This happens when an action was applied but its answer was lost and a different action came next: '
                        + 'the client no longer knows the game state. Start a new session.');
                }
            }
            const result = await executeAction(session, action, {
                includeRenderedFrame: wantsRenderedFrame(renderedFrame),
            });
            const body = {
                frame: result.frame,
                rendered_frame: result.rendered_frame,
                state: result.state,
                levels_completed: result.levels_completed,
                message: result.message,
                legend: session.intToName,
                projection: session.projectionCompression,
                win_levels: session.winLevels,
                available_actions: session.availableActions
            };
            if (result.again_truncated) body.again_truncated = true;
            session.actionCount++;
            session.lastAction = seq === null ? null : { action: String(action), payload: body };
            return body;
        });
        res.set('X-Action-Seq', String(session.actionCount));
        res.json(payload);
    } catch (e) {
        sendError(res, e);
    }
});

app.post('/snapshot', async (req, res) => {
    try {
        const { sessionId } = req.body;
        const session = getSession(sessionId);
        if (!session) return res.status(404).json({ error: SESSION_NOT_FOUND });
        const snapshotId = await runExclusive(session, () => {
            const id = newId('snapshot');
            session.snapshots.set(id, {
                levelIndex: session.lastPlayableLevelIndex ?? session.engine.currentLevelNum,
                actions: [...session.levelActionHistory],
            });
            return id;
        });
        res.json({ snapshotId });
    } catch (e) {
        sendError(res, e);
    }
});

app.post('/restore', async (req, res) => {
    try {
        const { sessionId, snapshotId, renderedFrame } = req.body;
        const session = getSession(sessionId);
        if (!session) return res.status(404).json({ error: SESSION_NOT_FOUND });
        const snapshot = session.snapshots.get(snapshotId);
        if (!snapshot) {
            return res.status(404).json({ error: 'Snapshot not found' });
        }
        const payload = await runExclusive(session, async () => {
            useSessionRng(session);
            session.engine.setLevel(snapshot.levelIndex);
            session.pixelUI = null;
            session.skipMessageLevels();
            session.levelActionHistory = [];
            // Replay silently (no grids, no PNG) but move the viewport as the live actions did; render once at the end.
            for (const action of snapshot.actions) {
                await executeAction(session, action, {
                    silent: true, captureFrames: 'camera', includeRenderedFrame: false,
                });
            }
            return observation(session, wantsRenderedFrame(renderedFrame));
        });
        res.json(payload);
    } catch (e) {
        sendError(res, e);
    }
});

app.get('/observe', async (req, res) => {
    try {
        const { sessionId, renderedFrame } = req.query;
        const session = getSession(sessionId);
        if (!session) return res.status(404).json({ error: SESSION_NOT_FOUND });
        const payload = await runExclusive(session, () => {
            const body = observation(session, wantsRenderedFrame(renderedFrame));
            delete body.win_levels;
            return body;
        });
        res.json(payload);
    } catch (e) {
        sendError(res, e);
    }
});

// Frees a session and its snapshots (the ARC service calls it when a scorecard closes).
app.post('/session/close', async (req, res) => {
    try {
        const { sessionId } = req.body;
        const session = gameSessions.get(sessionId);
        if (!session) return res.json({ closed: false });
        await runExclusive(session, () => gameSessions.delete(sessionId));
        res.json({ closed: true });
    } catch (e) {
        sendError(res, e);
    }
});

if (require.main === module) {
    // Sessions idle longer than PUZZLESCRIPT_SESSION_TTL_HOURS (default 24) are dropped.
    if (SESSION_TTL_MS > 0) {
        setInterval(() => sweepIdleSessions(), Math.min(SESSION_TTL_MS, 10 * 60 * 1000)).unref();
    }
    app.listen(port, host, () => console.log(`PuzzleEngine (Official) running on ${host}:${port}`));
}

module.exports = {
    app,
    gameSessions,
    Session,
    SessionHandler,
    createSessionFromSource,
    executeAction,
    getAvailableActions,
    loadGameSourceByName,
    renderSessionFrame,
    sweepIdleSessions,
};

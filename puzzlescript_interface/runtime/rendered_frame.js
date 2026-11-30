const zlib = require('zlib');
const { BaseUI } = require('puzzlescript');

// Pixels per sprite pixel in frame.png. 28 everywhere since 28 Nov 2026 (Docker had 28, a host-run
// runtime defaulted to 9). Set PUZZLESCRIPT_RENDER_SCALE=9 to reproduce older host-run images.
const DEFAULT_RENDER_SCALE = 28;
const RENDER_SCALE = Number(process.env.PUZZLESCRIPT_RENDER_SCALE || DEFAULT_RENDER_SCALE);
if (!Number.isInteger(RENDER_SCALE) || RENDER_SCALE < 1) {
    throw new Error('PUZZLESCRIPT_RENDER_SCALE must be a positive integer, not ' + process.env.PUZZLESCRIPT_RENDER_SCALE);
}

class HeadlessPixelUI extends BaseUI {
    renderLevelScreen() {}
    setPixel() {}
    checkIfCellCanBeDrawnOnScreen() { return true; }
    getMaxSize() {
        return { columns: Number.MAX_SAFE_INTEGER, rows: Number.MAX_SAFE_INTEGER };
    }
    drawCellsAfterRecentering() {}
    clearScreen() {}

    visibleCells(cells, levelIndex) {
        this.onLevelChange(levelIndex, cells, null);
        // Use the engine UI's own flickscreen/zoomscreen recentering rules.
        this.drawCells(cells.flat(), true);
        const top = this.windowOffsetRowStart;
        const left = this.windowOffsetColStart;
        const height = this.windowOffsetHeight || cells.length;
        const width = this.windowOffsetWidth || cells[0].length;
        return cells.slice(top, top + height).map(row => row.slice(left, left + width));
    }
}

function makeCrcTable() {
    const table = new Uint32Array(256);
    for (let n = 0; n < 256; n++) {
        let c = n;
        for (let k = 0; k < 8; k++) {
            c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
        }
        table[n] = c >>> 0;
    }
    return table;
}

const CRC_TABLE = makeCrcTable();

function crc32(buffer) {
    if (zlib.crc32) return zlib.crc32(buffer); // same CRC-32, native (Node >= 20.15 / 22.2)
    let crc = 0xffffffff;
    for (const byte of buffer) {
        crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8);
    }
    return (crc ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
    const typeBuffer = Buffer.from(type, 'ascii');
    const length = Buffer.alloc(4);
    length.writeUInt32BE(data.length, 0);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(crc32(Buffer.concat([typeBuffer, data])), 0);
    return Buffer.concat([length, typeBuffer, data, crc]);
}

function encodePng(width, height, rgba) {
    const signature = Buffer.from([
        0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
    ]);
    const ihdr = Buffer.alloc(13);
    ihdr.writeUInt32BE(width, 0);
    ihdr.writeUInt32BE(height, 4);
    ihdr[8] = 8; // bit depth
    ihdr[9] = 6; // RGBA
    ihdr[10] = 0; // compression
    ihdr[11] = 0; // filter
    ihdr[12] = 0; // interlace

    const stride = width * 4;
    const raw = Buffer.alloc((stride + 1) * height);
    for (let y = 0; y < height; y++) {
        raw[y * (stride + 1)] = 0;
        rgba.copy(raw, y * (stride + 1) + 1, y * stride, y * stride + stride);
    }

    return Buffer.concat([
        signature,
        pngChunk('IHDR', ihdr),
        pngChunk('IDAT', zlib.deflateSync(raw)),
        pngChunk('IEND', Buffer.alloc(0)),
    ]);
}

function scaleRgba(width, height, rgba, scale) {
    if (scale <= 1) {
        return { width, height, rgba };
    }
    const scaledWidth = width * scale;
    const scaledHeight = height * scale;
    const scaled = Buffer.alloc(scaledWidth * scaledHeight * 4);
    const rowBytes = scaledWidth * 4;
    // Same bytes as a per-pixel nearest-neighbour copy: widen each source row once, then repeat it.
    for (let y = 0; y < height; y++) {
        const rowStart = y * scale * rowBytes;
        let target = rowStart;
        for (let x = 0; x < width; x++) {
            const source = (y * width + x) * 4;
            const r = rgba[source], g = rgba[source + 1], b = rgba[source + 2], a = rgba[source + 3];
            for (let sx = 0; sx < scale; sx++) {
                scaled[target++] = r;
                scaled[target++] = g;
                scaled[target++] = b;
                scaled[target++] = a;
            }
        }
        for (let sy = 1; sy < scale; sy++) {
            scaled.copy(scaled, rowStart + sy * rowBytes, rowStart, rowStart + rowBytes);
        }
    }
    return { width: scaledWidth, height: scaledHeight, rgba: scaled };
}

function rgbaFromColor(color) {
    if (!color || color.isTransparent()) {
        return [0, 0, 0, 0];
    }
    const { r, g, b, a } = color.toRgb();
    return [r, g, b, a === null ? 255 : Math.round(a * 255)];
}

function visibleScene(session) {
    let cells;
    try {
        cells = session.engine.getCurrentLevelCells();
    } catch (e) {
        return null;
    }
    if (!cells || cells.length === 0 || !cells[0] || cells[0].length === 0) {
        return null;
    }
    if (cells.some(row => row.length !== cells[0].length)) {
        throw new Error('Unsupported ragged level: source rows have different widths.');
    }

    if (!session.pixelUI || session.pixelLevel !== session.engine.currentLevelNum) {
        session.pixelUI = new HeadlessPixelUI();
        session.pixelUI.onGameChange(session.gameData);
        session.pixelLevel = session.engine.currentLevelNum;
    }
    const ui = session.pixelUI;
    return { ui, cells: ui.visibleCells(cells, session.engine.currentLevelNum) };
}

function renderSessionVisualGrid(session) {
    const scene = visibleScene(session);
    if (!scene) return [];
    const {ui, cells} = scene;
    const signatures = session.visualSignatureToInt;
    const ids = cells.map(row => row.map(cell => {
        const pixels = ui.getPixelsForCell(cell);
        const signature = pixels.flat()
            .map(color => rgbaFromColor(color).join(','))
            .join('|');
        if (signatures.has(signature)) {
            return signatures.get(signature);
        }
        const limit = session.projectionCompression.max_combinations || 65536;
        if (signatures.size < limit) {
            const id = signatures.size;
            signatures.set(signature, id);
            // RGBA preserves all colours, including transparency; no palette clamping.
            session.visualPatterns[id] = pixels.map(row => row.map(rgbaFromColor));
            if (session.projectionCompression.mode === 'visible-cell-v1') {
                session.intToName[id] = `Visible texture ${id}`;
            }
            return id;
        }
        throw new Error('Visible texture dictionary exhausted; refusing to merge different textures.');
    }));
    session.projectionCompression.board_shape = [cells.length, cells[0].length];
    if (session.projectionCompression.mode === 'visible-cell-v1') return ids;
    // Four hexadecimal digits per tile, row-major, most significant first.
    // Fixed geometry from RESET onward keeps earlier frames and IDs interpretable.
    return ids.flatMap(row => [
        row.flatMap(id => [(id >>> 12) & 15, (id >>> 8) & 15]),
        row.flatMap(id => [(id >>> 4) & 15, id & 15]),
    ]);
}

function renderSessionFrame(session) {
    const scene = visibleScene(session);
    if (!scene) return null;
    const {ui, cells} = scene;

    const spriteHeight = ui.SPRITE_HEIGHT;
    const spriteWidth = ui.SPRITE_WIDTH;
    const rows = cells.length;
    const cols = cells[0].length;
    const width = cols * spriteWidth;
    const height = rows * spriteHeight;
    const rgba = Buffer.alloc(width * height * 4);

    for (let row = 0; row < rows; row++) {
        for (let col = 0; col < cols; col++) {
            const pixels = ui.getPixelsForCell(cells[row][col]);
            for (let py = 0; py < spriteHeight; py++) {
                for (let px = 0; px < spriteWidth; px++) {
                    const [r, g, b, a] = rgbaFromColor(pixels[py][px]);
                    const index =
                        ((row * spriteHeight + py) * width + (col * spriteWidth + px)) *
                        4;
                    rgba[index] = r;
                    rgba[index + 1] = g;
                    rgba[index + 2] = b;
                    rgba[index + 3] = a;
                }
            }
        }
    }

    const scaled = scaleRgba(width, height, rgba, RENDER_SCALE);
    const png = encodePng(scaled.width, scaled.height, scaled.rgba);
    return {
        mime_type: 'image/png',
        data_url: `data:image/png;base64,${png.toString('base64')}`,
        width: scaled.width,
        height: scaled.height,
    };
}

module.exports = { RENDER_SCALE, encodePng, renderSessionFrame, renderSessionVisualGrid, visibleScene };

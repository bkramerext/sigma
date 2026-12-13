import sloganContours from './home-slogan-edges.json';
// SIGMA Beam 41. Draw in the original artwork's 1536 x 1024 coordinate system.
// Immutable bevel samples from the six paths below, spaced at most 1.6 px apart.
import segments from './home-beam-edges.json';
export function mountHomeBeam(shell, backdrop) {
    const host = shell.querySelector('.home-atmosphere');
    if (!host)
        return;
    const canvas = document.createElement('canvas'), ctx = canvas.getContext('2d');
    if (!ctx)
        return;
    const layer = document.createElement('div'), shadesLayer = document.createElement('div');
    const controller = new AbortController(), { signal } = controller;
    const reduced = matchMedia('(prefers-reduced-motion: reduce)'), compact = matchMedia('(max-width: 900px)');
    layer.style.cssText = 'position:absolute;inset:0;pointer-events:none';
    shadesLayer.style.cssText = 'position:absolute;transform-origin:0 0';
    canvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;mix-blend-mode:screen';
    const chart = document.createElement('div');
    chart.style.cssText = shadesLayer.style.cssText;
    layer.append(chart, shadesLayer, canvas);
    host.append(layer);
    // Reveal only the composed artwork, never the uncorrected source followed
    // by a visibly shifted logo/chart on a later frame.
    const reveal = () => host.classList.add('home-art-ready');
    const p = { 'Beam width': 1.00, 'Brightness': 0.70, 'Scattering': 0.95, 'Scintillation': 1.10, 'Deflection': 0.95, 'Spread': 0.75, 'Flow speed': 0.95, 'Letter shine': 1.10 };
    // Critical line Re(s)=1/2. The artwork has independent horizontal and vertical scales.
    const ordinates = [21.022039638771555, 14.134725141734694, -14.134725141734694, -21.022039638771555];
    const zeros = ordinates.map(t => [1195, 467.5 - 5 * t, 1]);
    const lights = [...zeros,
        [1109, 11, 1], [1222, 85, .73], [1081, 169, .51], [1141, 185, .76], [1134, 199, .84], [1143, 237, .74], [1419, 244, 1], [1397, 258, .86],
        [1391, 714, 1], [1256, 760, .73], [1265, 805, 1], [1108, 838, .64], [949, 891, 1], [758, 967, .91], [736, 924, .8], [831, 919, .65], [843, 786, .9], [873, 833, .9], [979, 741, .73], [1002, 722, .52], [554, 884, .46], [828, 766, .54], [670, 920, .4], [768, 818, .49], [775, 953, .59]];
    // Keep original source IDs stable. The fourth positive zero is above the dotted line.
    const extraZeros = [25.01085758014569, -25.01085758014569, -30.42487612585951]
        .map(t => [1195, 467.5 - 5 * t, 1]);
    lights.push(...extraZeros);
    const isZero = i => i < 4 || i >= lights.length - extraZeros.length;
    const nodes = lights.map(([x, y]) => [x, y]);
    // Remap just the painted light centers, leaving the source PNG and axes intact.
    const dotScale = .70;
    function positionZeros(img) {
        // Move the baked-in emblem and wordmark together. Feather only the surrounding field.
        const logo = document.createElement('canvas');
        logo.width = 470;
        logo.height = 400;
        logo.style.cssText = 'position:absolute;left:550px;top:0;width:470px;height:400px;mix-blend-mode:normal';
        const ink = logo.getContext('2d');
        ink.drawImage(img, 530, 0, 470, 400, 0, 0, 470, 400);
        ink.globalCompositeOperation = 'destination-in';
        for (const gradient of [ink.createLinearGradient(0, 0, 470, 0), ink.createLinearGradient(0, 0, 0, 400)]) {
            gradient.addColorStop(0, 'transparent');
            gradient.addColorStop(.125, 'white');
            gradient.addColorStop(.875, 'white');
            gradient.addColorStop(1, 'transparent');
            ink.fillStyle = gradient;
            ink.fillRect(0, 0, 470, 400);
        }
        chart.append(logo);
        const patch = document.createElement('canvas');
        patch.width = 84;
        patch.height = 320;
        patch.style.cssText = 'position:absolute;left:1153px;top:310px;width:84px;height:320px;mix-blend-mode:normal';
        const g = patch.getContext('2d');
        g.drawImage(img, 1153, 310, 84, 320, 0, 0, 84, 320);
        const raw = g.getImageData(0, 0, 84, 320).data, out = g.createImageData(84, 320);
        const anchors = [[310, 310], [461, 461], [475, 475], [629, 629]];
        zeros.forEach(([, y], i) => {
            const old = [372.4, 417, 535, 585.8][i];
            for (const delta of [-9, 9])
                anchors.push([y + delta, old + delta]);
        });
        anchors.sort((a, b) => a[0] - b[0]);
        for (let j = 0; j < 320; j++) {
            const y = j + 310.5, index = anchors.findIndex(a => a[0] >= y);
            if (index < 1)
                continue;
            const [a, b] = anchors[index - 1], [c, d] = anchors[index];
            const shift = b + (d - b) * (y - a) / (c - a) - y;
            if (Math.abs(shift) < .001)
                continue;
            for (let i = 0; i < 84; i++) {
                const u = Math.min(1, (42 - Math.abs(i - 41.5)) / 22);
                const row = j + shift * u * u * (3 - 2 * u), lo = Math.floor(row), frac = row - lo;
                const center = zeros.find(([, cy]) => Math.abs(y - cy) < 15);
                if (center) {
                    const dx = i - 41.5, dy = y - center[1], r = Math.hypot(dx, dy);
                    if (r < 15) {
                        const scale = (1 / dotScale - 1) * Math.min(1, (15 - r) / 10);
                        const sx = i + dx * scale, sy = row + dy * scale;
                        const ix = Math.floor(sx), iy = Math.floor(sy), fx = sx - ix, fy = sy - iy;
                        for (let ch = 0; ch < 3; ch++) {
                            const q = 4 * (iy * 84 + ix) + ch;
                            out.data[4 * (j * 84 + i) + ch] = (1 - fy) * ((1 - fx) * raw[q] + fx * raw[q + 4]) + fy * ((1 - fx) * raw[q + 336] + fx * raw[q + 340]);
                        }
                        out.data[4 * (j * 84 + i) + 3] = 255;
                        continue;
                    }
                }
                const k = 4 * (j * 84 + i), p = 4 * (lo * 84 + i);
                for (let ch = 0; ch < 3; ch++)
                    out.data[k + ch] = raw[p + ch] * (1 - frac) + raw[p + 336 + ch] * frac;
                out.data[k + 3] = 255;
            }
        }
        g.putImageData(out, 0, 0);
        const halo = document.createElement('canvas');
        halo.width = halo.height = 32;
        const brush = halo.getContext('2d');
        brush.drawImage(img, 1179, 356, 32, 32, 0, 0, 32, 32);
        const fade = brush.createRadialGradient(16, 16, 6, 16, 16, 16);
        fade.addColorStop(0, '#fff');
        fade.addColorStop(1, 'transparent');
        brush.globalCompositeOperation = 'destination-in';
        brush.fillStyle = fade;
        brush.fillRect(0, 0, 32, 32);
        for (const [, cy] of extraZeros)
            g.drawImage(halo, 42 - 16 * dotScale, cy - 310 - 16 * dotScale, 32 * dotScale, 32 * dotScale);
        // Keep the corrected chart visible even with reduced motion.
        chart.append(patch);
        reveal();
    }
    function prepareArtwork() {
        try { if (backdrop.naturalWidth) positionZeros(backdrop); }
        finally { reveal(); }
    }
    if (backdrop.complete)
        prepareArtwork();
    else {
        backdrop.addEventListener('load', prepareArtwork, { signal });
        backdrop.addEventListener('error', reveal, { signal });
    }
    const shades = lights.map(([x, y, b], i) => {
        let d = document.createElement('div'), r = (7 + 10 * b) * (isZero(i) ? dotScale : 1);
        d.style.cssText = 'position:absolute;left:' + (x - r) + 'px;top:' + (y - r) + 'px;width:' + 2 * r + 'px;height:' + 2 * r + 'px;background:radial-gradient(#020711 0%,#020711b0 35%,transparent 74%)';
        shadesLayer.append(d);
        return d;
    });
    function snap(pt) {
        let nearest = null, best = Math.min(21, 16 / scale);
        for (const n of nodes) {
            let d = Math.hypot(pt[0] - n[0], pt[1] - n[1]);
            if (d < best) {
                best = d;
                nearest = n;
            }
        }
        return nearest;
    }
    let time = 0, travel = 0;
    let source = null, aim = null, scale, offset, dpr, sparks = [], seed = 17;
    function resize() {
        const bounds = host.getBoundingClientRect();
        scale = Math.max(bounds.width / 1536, bounds.height / 1024);
        offset = (bounds.width - 1536 * scale) * (compact.matches ? .35 : .5);
        shadesLayer.style.transform = 'translateX(' + offset + 'px) scale(' + scale + ')';
        chart.style.transform = shadesLayer.style.transform;
        dpr = Math.min(devicePixelRatio, 2);
        canvas.width = Math.round(bounds.width * dpr);
        canvas.height = Math.round(bounds.height * dpr);
        ctx.setTransform(scale * dpr, 0, 0, scale * dpr, offset * dpr, 0);
    }
    window.addEventListener('resize', resize, { signal });
    const observer = new ResizeObserver(resize);
    observer.observe(host);
    signal.addEventListener('abort', () => observer.disconnect(), { once: true });
    resize();
    // Coordinates relative to the original 360 x 290 logo region. Only the overlay uses these paths.
    const outlines = [
        'M92 21H252L254 61Q248 30 214 32H140L195 95L126 167H205Q250 168 262 134L258 182H85L162 101Z',
        'M59 225Q51 208 38 215C17 235 78 231 61 264Q51 279 23 272L24 257Q32 277 48 271C71 249 23 250 25 226Q27 206 59 214Z',
        'M79 216H102L95 219V269L102 273H78L86 269V220Z',
        'M173 230C166 209 127 210 129 245Q130 277 164 269V249L156 246H180L174 249V270C106 294 95 199 171 217L174 216Z',
        'M189 273L197 269L207 212L231 259L254 212L264 269L271 273H249L254 269L249 229L227 273L208 229L202 269L209 273Z',
        'M278 273L286 268L311 212L336 269L344 273H319L325 269L318 253H295L290 269L296 273ZM297 250H317L307 225Z'
    ];
    const edges = segments.map(([x, y, u, v, id]) => ({ x: x + 20, y, u, v, id }));
    // Intersect the projected cone with the individual bevel segments.
    const mask = new Path2D();
    mask.rect(-5000, -5000, 12000, 12000);
    for (const d of outlines)
        mask.addPath(new Path2D(d));
    // Measure copper thickness once, along the inward normal of each bevel.
    for (const edge of edges) {
        const { x, y, u, v, id } = edge, X = x + u / 2, Y = y + v / 2, len = Math.hypot(u, v);
        let nx = -v / len, ny = u / len, inside = false;
        const px = X + .01 * nx, py = Y + .01 * ny;
        for (const b of edges) {
            if (b.id === id && (b.y > py) != (b.y + b.v > py) && px < b.x + (py - b.y) * b.u / b.v)
                inside = !inside;
        }
        if (!inside) {
            nx = -nx;
            ny = -ny;
        }
        let width = 15;
        for (const b of edges) {
            if (b === edge || b.id !== id)
                continue;
            const det = nx * b.v - ny * b.u;
            if (Math.abs(det) < 1e-8)
                continue;
            const d = ((b.x - X) * b.v - (b.y - Y) * b.u) / det;
            const t = ((b.x - X) * ny - (b.y - Y) * nx) / det;
            if (d > 0 && d < width && t >= 0 && t <= 1)
                width = d;
        }
        edge.heat = .25 + .75 * width / 15;
    }
    // Closed subpaths in artwork coordinates, in the same order as the slogan SVG.
    const sloganEdges = [];
    sloganContours.forEach((paths, index) => {
        for (const points of paths)
            points.forEach(([x, y], j) => {
                const [X, Y] = points[(j + 1) % points.length], u = X - x, v = Y - y;
                if (u * u + v * v > .0001)
                    sloganEdges.push({ x: x - 37, y, u, v, id: 6 + index, heat: .25 });
            });
    });
    // Test the cursor against the printed strokes, including holes and contour boundaries.
    const sloganLetters = sloganContours.map((paths, i) => {
        const segments = sloganEdges.filter(e => e.id === 6 + i);
        const xs = segments.map(e => e.x), ys = segments.map(e => e.y);
        return { segments, left: Math.min(...xs), right: Math.max(...xs), top: Math.min(...ys), bottom: Math.max(...ys) };
    });
    function sloganAt(X, Y) {
        for (const { segments, left, right, top, bottom } of sloganLetters) {
            if (X < left || X > right || Y < top || Y > bottom)
                continue;
            let inside = false;
            for (const { x, y, u, v } of segments) {
                const dx = X - x, dy = Y - y, dot = dx * u + dy * v;
                if (Math.abs(dx * v - dy * u) < 1e-8 && dot >= 0 && dot <= u * u + v * v)
                    return segments;
                if ((y > Y) != (y + v > Y) && X < x + dy * u / v)
                    inside = !inside;
            }
            if (inside)
                return segments;
        }
        return null;
    }
    let focus = 0;
    function contact([X, Y]) {
        focus = 0;
        if (X < 430 || X > 1340 || Y < -96 || Y > 655)
            return null;
        const dx = X - source[0], dy = Y - source[1], L = Math.hypot(dx, dy);
        if (!L)
            return null;
        const c = dx / L, s = dy / L, w = p['Beam width'];
        const radius = w * (5 + .161 * p.Spread * .26 * Math.min(L, 980));
        let inside = false, best = Infinity;
        const samples = [];
        const small = Y > 382;
        if (small && compact.matches)
            return null;
        const candidates = small ? sloganAt(X, Y) : edges;
        if (!candidates)
            return null;
        for (const { x, y, u, v, id, heat } of candidates) {
            if (!small && (y > Y) != (y + v > Y) && X < x + (Y - y) * u / v)
                inside = !inside;
            const t = Math.min(1, Math.max(0, ((X - x) * u + (Y - y) * v) / (u * u + v * v)));
            const d = (X - x - t * u) ** 2 + (Y - y - t * v) ** 2;
            best = Math.min(best, d);
            if (d > (radius * 1.32 + 2) ** 2)
                continue;
            const ax = x + u * .5 - X, ay = y + v * .5 - Y;
            const along = ax * c + ay * s, cross = ay * c - ax * s;
            const q = (along / (1.32 * radius)) ** 2 + (cross / radius) ** 2;
            if (!(q < 1))
                continue;
            const tangent = Math.atan2(v, u), incidence = Math.atan2(dy, dx);
            const weight = (small ? .52 : 1) * (1 - q) ** 2 * (.4 + .6 * Math.abs(Math.sin(incidence - tangent))) * (along > 0 ? .68 : 1);
            samples.push({ id, x, y, u, v, heat, weight, tangent, normal: tangent + (Math.sin(incidence - tangent) > 0 ? -1 : 1) * Math.PI / 2, reflection: 2 * tangent - incidence });
        }
        const gap = inside ? 0 : Math.max(0, Math.sqrt(best) - 2.5);
        const u = Math.min(1, gap / 165);
        focus = 1 - u * u * (3 - 2 * u);
        if (!samples.length)
            return null;
        let total = 0, incident = 0, peak = samples[0];
        for (const a of samples) {
            incident += a.weight;
            a.weight *= a.heat;
            total += a.weight;
            a.sum = total;
            if (a.weight > peak.weight)
                peak = a;
        }
        return { id: peak.id, samples, total, coverage: Math.min(1, incident / Math.max(2, radius * .44)) * total / incident };
    }
    function strike(h) {
        const target = random() * h.total;
        const a = h.samples.find(a => a.sum >= target) || h.samples[0], t = random();
        return { ...a, x: a.x + t * a.u, y: a.y + t * a.v };
    }
    const glyphs = outlines.map(d => new Path2D(d));
    // Small specular highlights registered to bright facets of the original copper.
    const facets = [
        [150, 23, 1, 0], [201, 23, .66, 0], [252, 58, .68, 1.46], [153, 48, .48, .84],
        [193, 94, 1, .74], [137, 128, .49, -.81], [107, 159, .88, -.81], [121, 181, .94, 0],
        [194, 168, .67, 0], [237, 161, .72, -.5], [258, 141, .46, -1.1],
        [41, 212, .84, -.1], [29, 230, .48, .68], [24, 269, .78, .36], [90, 218, .46, 0],
        [89, 242, .58, 1.55], [149, 272, .78, .13], [133, 220, .39, -.65], [174, 247, .49, 0],
        [206, 229, .53, -.3], [225, 254, .45, 1.16], [254, 224, .56, 1.4],
        [312, 214, .85, 1.13], [299, 251, .44, 0], [339, 272, .58, .15]
    ].map(([x, y, size, angle], i) => {
        const shade = document.createElement('div'), r = 4 + size * 6;
        shade.style.cssText = 'position:absolute;opacity:0;left:' + (608 + x - r) + 'px;top:' + (60 + y - r) + 'px;width:' + 2 * r + 'px;height:' + 2 * r + 'px;background:radial-gradient(#4a1302,transparent 72%)';
        shadesLayer.append(shade);
        return { x, y, size, angle, shade, index: 37 + i };
    });
    function glintVariation(t, index) {
        const drift = noise(t * (.79 + .21 * noise(index + 12)) + index * 47.2);
        return 1 - .22 * drift;
    }
    function glints(t, gain) {
        for (const { x, y, size, angle, shade, index } of facets) {
            const q = .5 + .5 * Math.tanh(7 * (twinkleAt(index, t) - .5));
            shade.style.opacity = Math.min(1, gain) * .34 * (1 - q) ** 2;
            if (!gain)
                continue;
            const strength = q * q * gain * size * glintVariation(t, index);
            ctx.save();
            ctx.translate(608 + x, 60 + y);
            ctx.rotate(angle);
            glow(0, 0, 10 + 11 * size, .84 * strength);
            ctx.scale(1, .135);
            glow(0, 0, 13 + 14 * size, strength);
            ctx.scale(.12, 6);
            glow(0, 0, 9 * size, .65 * strength);
            ctx.restore();
        }
    }
    function shine(t) {
        const gain = p['Letter shine'];
        glints(t, gain);
        if (!gain)
            return;
        for (const faces of glyphs) {
            ctx.save();
            ctx.translate(608, 60);
            ctx.clip(faces, 'evenodd');
            // Soft reflections drift independently over the existing copper facets.
            for (const [x, y, r, f, phase] of [[158, 29, 65, .87, 1], [173, 94, 47, 1.1, 2], [119, 174, 61, .94, 4], [223, 173, 62, 1.18, 5], [41, 238, 39, 1.21, 2], [90, 237, 38, 1, 1], [148, 246, 48, .88, 4], [232, 244, 44, 1.08, 3], [312, 248, 40, .98, 0]]) {
                const a = t * f + phase, q = .5 + .5 * Math.sin(a);
                glow(x + 13 * Math.cos(a * .73), y + 17 * Math.sin(a * .81), r, gain * (.03 + .32 * q * q));
            }
            const center = 181 + 202 * Math.sin(.57 * t - .65);
            const g = ctx.createLinearGradient(center - 84, 118, center + 84, 162);
            for (const [stop, color] of [[0, '#ff6a0000'], [.34, '#ff922916'], [.48, '#ffbd6036'], [.5, '#ffeeb75c'], [.53, '#ffbc632f'], [.7, '#ff8a1811'], [1, '#ff6a0000']])
                g.addColorStop(stop, color);
            ctx.fillStyle = g;
            ctx.globalAlpha = Math.min(1, gain * .69);
            ctx.fillRect(0, 0, 360, 290);
            ctx.lineWidth = 2;
            ctx.strokeStyle = g;
            ctx.globalAlpha = Math.min(1, gain * .92);
            ctx.stroke(faces);
            ctx.restore();
        }
    }
    function twinkleAt(i, clock) {
        if (i < lights.length - extraZeros.length)
            clock *= 1.25;
        const t = clock * (.82 + .27 * noise(i + 35)) + i * 73.31;
        return .20 + .45 * noise(t * .33) + .15 * noise(t * .53 + 51);
    }
    function luminosity(value) { return .91 + .18 * value; }
    // Fast rise and slower decay. Each star has its own timing and occasional double flashes.
    function starEnergy(i, clock, pulse) {
        const seed = 173 * i + 41;
        const t = clock * (1.04 + .58 * noise(seed)) + seed;
        const slot = Math.floor(t), u = t - slot;
        const a = noise(slot + 5821), b = noise(slot + 7397);
        const age = u - (.04 + .31 * b);
        const flash = x => x <= 0 ? 0 : (1 - Math.exp(-x * 32)) * Math.exp(-x * (6 + 4 * b));
        const burst = (.23 + .99 * a) * (flash(age) + (b > .54 ? .63 * flash(age - .14 - .09 * a) : 0));
        const flutter = (noise(t * 5.7) - .5) * .43 + (noise(t * 11.3 + 62) - .5) * .19;
        const fade = Math.min(1, (1 - u) * 7);
        return Math.min(1, Math.max(.025, .36 + 1.32 * (pulse - .5) + flutter + burst * fade));
    }
    function emitter(clock) {
        const starClock = clock * .2;
        let power = 0;
        for (const [i, n] of nodes.entries()) {
            const base = lights[i][2], pulse = twinkleAt(i, clock);
            const intensity = base * luminosity(pulse);
            if (n === source)
                power = intensity;
            // Keep rapid changes local to the light so the beam retains its own rhythm.
            const visiblePulse = twinkleAt(i, starClock);
            const shimmer = starEnergy(i, starClock, visiblePulse), peak = shimmer * shimmer;
            shades[i].style.opacity = (isZero(i) ? .44 : .79) * (1 - shimmer);
            const size = isZero(i) ? dotScale : 1;
            ctx.save();
            ctx.translate(...n);
            ctx.scale(size, size);
            glow(0, 0, (16 + 16 * base) * (.91 + .16 * shimmer), base * luminosity(visiblePulse) * (.08 + .82 * shimmer));
            glow(0, 0, 4 + 6 * shimmer, (.44 + .56 * base) * peak);
            ctx.scale(1, .105);
            glow(0, 0, 17 + 11 * peak, base * peak);
            ctx.scale(.105, 7);
            glow(0, 0, 10 + 7 * peak, .76 * base * peak);
            ctx.restore();
        }
        return power;
    }
    let lastGlyph = -1, burst = 0;
    // Seed a vertically repeating field in artwork coordinates. Each cell holds three layers of drifting dust.
    const dust = new Map();
    function cell(i, j) {
        j = ((j % 48) + 48) % 48;
        const key = i + 256 * j;
        if (dust.has(key))
            return dust.get(key);
        let z = (Math.imul(key, 2654435761) ^ 0x217ae34) >>> 0;
        const rand = () => ((z = Math.imul(1664525, z) + 1013904223 >>> 0) / 4294967296);
        const points = [];
        for (let n = 0; n < 430; n++) {
            const x = (i + rand()) * 48, y = (j + rand()) * 48, d = n % 3;
            const clump = .78 + .23 * Math.sin(.071 * x + .09 * y) + .21 * Math.cos(.19 * x - .04 * y);
            points.push([x, y - j * 48, d, rand() * 6.28, rand() ** 3 * clump, rand()]);
        }
        dust.set(key, points);
        return points;
    }
    // Smooth, irregular pressure variations. Independent of the collision RNG.
    function noise(t) {
        const i = Math.floor(t), u = t - i;
        function sample(n) { let a = Math.imul(n ^ 37171, 0x45d9f3b); a = Math.imul(a ^ (a >>> 16), 0x45d9f3b); return ((a ^ (a >>> 16)) >>> 0) / 4294967296; }
        return sample(i) + (sample(i + 1) - sample(i)) * u * u * (3 - 2 * u);
    }
    // Sample the same outgoing wave at each distance, including the letter.
    const pressure = new Float32Array(320), speed = 875;
    let pathLength = 0;
    // Irregular overpressure events on top of a steady beam.
    // Build a continuous irregular envelope once, independent of frame rate and spark RNG.
    const envelope = [{ t: 0, power: 1, crest: 0 }];
    function extendFlow() {
        let seed = 37157;
        const next = () => ((seed = Math.imul(seed, 1664525) + 1013904223 >>> 0) / 4294967296);
        let t = 0, crest = 0;
        function knot(dt, power, peak = false) {
            t += dt;
            if (peak)
                crest++;
            envelope.push({ t, power, crest });
        }
        return until => {
            while (t < until) {
                const first = t === 0, second = crest === 1;
                const count = first ? 1 : second ? 3 : next() < .48 ? 1 : 2 + Math.floor(next() * 3);
                knot(first ? .84 : second ? 1.12 : .85 + next() * 2.45, 1);
                const load = 1.40 + .32 * next();
                knot(.48 + .6 * next(), load);
                for (let n = 0; n < count; n++) {
                    if (n)
                        knot(.09 + .14 * next(), 1.19 + .32 * next());
                    knot(.07 + .11 * next(), 1.94 + .53 * next(), true);
                }
                knot(.19 + .22 * next(), 1);
            }
        };
    }
    const ensureFlow = extendFlow();
    function segmentAt(t) {
        if (t <= 0)
            return 0;
        ensureFlow(t + .001);
        let lo = 0, hi = envelope.length - 1;
        while (hi - lo > 1) {
            const mid = (hi + lo) >> 1;
            if (envelope[mid].t <= t)
                lo = mid;
            else
                hi = mid;
        }
        return lo;
    }
    function phaseAt(t) { return envelope[segmentAt(t)].crest; }
    function wave(t) {
        if (t <= 0)
            return 1;
        const i = segmentAt(t), a = envelope[i], b = envelope[i + 1];
        const u = (t - a.t) / (b.t - a.t);
        return a.power + (b.power - a.power) * u * u * (3 - 2 * u) + .038 * (noise(12 * t) - noise(0));
    }
    function stir(clock, L) {
        const i = nodes.indexOf(source), v = p['Flow speed'];
        pathLength = L < 305 ? Math.hypot(L, 155 * (1 - focus) * (1 - L / 305) ** 2) : L;
        const now = luminosity(twinkleAt(i, clock));
        for (let j = 0; j < pressure.length; j++) {
            const delay = j * 7 / speed;
            const relative = v > 0 ? luminosity(twinkleAt(i, clock - delay / v)) / now : 1;
            pressure[j] = wave(travel - delay) * relative;
        }
    }
    function atDistance(distance) {
        const u = Math.min(318, Math.max(0, distance / 7)), i = Math.floor(u);
        return pressure[i] + (pressure[i + 1] - pressure[i]) * (u - i);
    }
    // Near the axis, pressure displaces grains radially with depth.
    // Ambient motion in artwork coordinates continues independently of pressure.
    function driftX(clock, phase, size, d) {
        return (4 + d) * Math.sin(phase + clock * (.39 + .52 * size)) + 3 * Math.sin(phase * 5 + clock * .74);
    }
    function driftY(clock, phase, size, d) {
        return (5 + 2 * d) * Math.cos(phase * 3 + clock * (.45 + .39 * (1 - size))) + 3 * Math.sin(phase + clock * .58);
    }
    // Fixed, jagged apertures. Project each slit through the illuminated volume.
    const apertures = nodes.map((_, index) => {
        let seed = (index + 91) * 1031;
        const pick = () => ((seed = Math.imul(seed, 1664525) + 1013904223 >>> 0) / 4294967296);
        const angle = pick() * Math.PI, cs = Math.cos(angle), sn = Math.sin(angle);
        const length = .48 + .42 * pick(), bend = (pick() - .5) * .55;
        const knots = Array.from({ length: 11 }, (_, j) => {
            const x = (j - 5) * length / 5;
            return [x, bend * x * x + (pick() - .5) * .16, .055 + .12 * pick()];
        });
        const profile = Array.from({ length: 201 }, (_, i) => {
            const u = i / 100 - 1;
            let value = .12 * Math.exp(-5 * u * u);
            for (const [x, y, width] of knots) {
                value += Math.exp(-((u - x * .84 - y) ** 2) / (width * width)) * (.24 + .76 * Math.exp(-15 * x * x));
            }
            return value + 1.55 * Math.exp(-90 * u * u);
        });
        return { knots, cs, sn, profile, length };
    });
    let slit;
    function faceLight(x, y) {
        const a = x * slit.cs + y * slit.sn, b = y * slit.cs - x * slit.sn;
        const u = Math.min(9.999, Math.max(0, 5 + a * 5 / slit.length)), i = Math.floor(u);
        const m = slit.knots[i], n = slit.knots[i + 1];
        const off = b - m[1] - (n[1] - m[1]) * (u - i);
        return .17 + 2.1 * Math.exp(-off * off / (.04 + m[2]) / .34 - 3 * a * a);
    }
    function apertureGlow(k) {
        const { cs, sn, knots } = slit;
        for (const [x, y, w] of knots)
            glow(9 * (x * cs - y * sn), 9 * (x * sn + y * cs), 2 + 14 * w, k * .41);
    }
    function axial(x, y, dx, dy, L, w, k, clock) {
        const radius = w * (9 + 144 * p.Spread) * (1 - .8 * focus), aspect = 155 / Math.hypot(155, L);
        const a = Math.atan2(dy, dx), c = Math.cos(a), s = Math.sin(a);
        ctx.save();
        ctx.translate(608, 60);
        ctx.clip(mask, 'evenodd');
        ctx.translate(x - 608, y - 60);
        for (let i = 0; i < 28; i++) {
            const z = (i + .5) / 28, t = z / (1.72 - .72 * z), r = 4 * w + t * radius;
            ctx.save();
            ctx.translate(t * dx, t * dy);
            ctx.rotate(a);
            ctx.scale(r * aspect, r);
            const g = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
            g.addColorStop(0, '#ffdf9e');
            g.addColorStop(.24, '#ff982faa');
            g.addColorStop(.67, '#ff692344');
            g.addColorStop(1, '#ff570000');
            ctx.fillStyle = g;
            ctx.globalAlpha = Math.min(1, k * .078 * (.65 + .42 * atDistance(t * pathLength)));
            ctx.fillRect(-1, -1, 2, 2);
            ctx.restore();
        }
        const R = radius + 24;
        const fall = clock * 6;
        for (let j = Math.floor((Math.min(y, y + dy) - R - fall) / 48); j <= Math.floor((Math.max(y, y + dy) + R - fall) / 48); j++)
            for (let i = Math.floor((Math.min(x, x + dx) - R) / 48); i <= Math.floor((Math.max(x, x + dx) + R) / 48); i++) {
                for (const [px, py, d, phase, light, size] of cell(i, j)) {
                    const n = d * 3 + Math.floor(phase * .477), z = (n + .55) / 9, t = z / (1.72 - .72 * z);
                    const X = px - x + driftX(clock, phase, size, d), Y = py + j * 48 + fall - y + driftY(clock * .5, phase, size, d), r = 5 * w + t * radius;
                    const q = (((X * c + Y * s - t * L) / aspect) ** 2 + (Y * c - X * s) ** 2) / (r * r);
                    if (q >= 1)
                        continue;
                    const force = atDistance(t * pathLength);
                    const flicker = Math.sin(phase * 3 + travel * 12 + X * .08 + Y * .13);
                    const power = faceLight((X - dx * t) / r, (Y - dy * t) / r) * k * (.75 + light * 4.3) * (1 - q) ** 1.45 * (.44 + force) * (.94 + .32 * flicker);
                    if (power < .055)
                        continue;
                    const b = (.32 + size * .56) * (.78 + .39 * t);
                    const expansion = (.34 + Math.max(0, force - .99) + .04 * flicker) * (.06 + .13 * size);
                    const mx = X + (X - dx * t) * expansion + dx * t * force * .044;
                    const my = Y + (Y - dy * t) * expansion + dy * t * force * .044;
                    ctx.globalAlpha = Math.min(1, power);
                    ctx.fillStyle = light > .42 ? '#fff2c7' : '#ffac54';
                    ctx.fillRect(mx - b / 2, my - b / 2, b, b);
                }
            }
        glow(0, 0, 48, k);
        apertureGlow(k);
        ctx.restore();
    }
    function transmit(clock, k, dt) {
        const [x, y] = source, dx = aim[0] - x, dy = aim[1] - y, L = Math.hypot(dx, dy), w = p['Beam width'];
        slit = apertures[nodes.indexOf(source)];
        stir(clock, L);
        if (!w || !k)
            return;
        if (L < 305) {
            const u = Math.max(0, (L - 50) / 255), side = L < 1 ? 0 : 1 - (1 - u * u * (3 - 2 * u)) * (1 - focus);
            axial(x, y, dx, dy, L, w, k * (1 - side), clock);
            if (!side)
                return;
            k *= side;
        }
        const c = dx / L, s = dy / L, spread = .161 * p.Spread * w * (1 - .74 * focus), reach = Math.min(L, 980), R = 5 * w + spread * reach;
        ctx.save();
        ctx.translate(608, 60);
        ctx.clip(mask, 'evenodd');
        ctx.translate(x - 608, y - 60);
        ctx.rotate(Math.atan2(dy, dx));
        // Overlap soft cross sections so the cone has no visible boundary.
        const sections = 64;
        for (let i = 0; i < sections; i++) {
            const u = (i + .5) / sections, r = 4 * w + spread * reach * u;
            ctx.save();
            ctx.translate(L * u, 0);
            ctx.scale(L / sections * 3 + r * .43, r * 1.15);
            const haze = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
            for (const [stop, col] of [[0, '#ffcc84'], [.14, '#ff923eae'], [.48, '#f962213a'], [1, '#f2571400']])
                haze.addColorStop(stop, col);
            ctx.fillStyle = haze;
            ctx.globalAlpha = Math.min(1, k * (1.47 + .78 * focus * u ** 3) * (.65 + .45 * atDistance(u * pathLength)) / (3 + r * .43 * sections / L) / (1 + u * 2.6));
            ctx.fillRect(-1, -1, 2, 2);
            ctx.restore();
        }
        const fall = clock * 6;
        for (let j = Math.floor((Math.min(y, aim[1]) - R - 40 - fall) / 48); j <= Math.floor((Math.max(y, aim[1]) + R + 40 - fall) / 48); j++)
            for (let i = Math.floor((Math.min(x, aim[0]) - R - 40) / 48); i <= Math.floor((Math.max(x, aim[0]) + R + 40) / 48); i++) {
                const X = i * 48 + 24 - x, Y = j * 48 + fall + 24 - y, b = X * c + Y * s;
                if (b < -56 || b > L + R + 56 || Math.abs(Y * c - X * s) > R + 56)
                    continue;
                for (const [px, py, d, phase, light, size] of cell(i, j)) {
                    const ax = px - x + driftX(clock, phase, size, d), ay = py + j * 48 + fall - y + driftY(clock * .5, phase, size, d), l = c * ax + s * ay, h = c * ay - s * ax;
                    const r = 5 * w + Math.min(reach, l * reach / L) * spread;
                    if (l < 0 || l > L + R || Math.abs(h) > r)
                        continue;
                    const falloff = (h / r) ** 2 + (Math.max(0, l - L) / R) ** 2;
                    if (falloff >= 1)
                        continue;
                    const force = atDistance(Math.min(1, l / L) * pathLength);
                    const flutter = Math.sin(travel * 13 + phase + l * .064 + h * .15);
                    const profile = slit.profile[Math.round(100 + 100 * h / r)];
                    const power = k * (.65 + light * 4.1) * (1 - falloff) ** 1.6 * (.22 + profile) * (.45 + force) * (.94 + .31 * flutter) * (1.35 - .48 * Math.min(1, l / L));
                    if (power < .055)
                        continue;
                    const diameter = (.33 + size * .59) * (.88 + d * .09) * (.82 + .23 * l / L);
                    const push = (.25 + Math.max(0, force - .99)) * (5 + size * 9) * Math.min(1, l / 52);
                    const mx = l + push, my = h + push * (h / r * .39 + .13 * flutter);
                    if (power > .88) {
                        const heat = Math.min(1, (power - .88) * .27);
                        ctx.globalAlpha = heat * .19;
                        ctx.fillStyle = '#ff7720';
                        ctx.fillRect(mx - 1.45, my - 1.45, 2.9, 2.9);
                        ctx.globalAlpha = heat * .72;
                        ctx.fillStyle = '#ffba61';
                        ctx.fillRect(mx - .54, my - .54, 1.08, 1.08);
                    }
                    ctx.globalAlpha = Math.min(1, power);
                    ctx.fillStyle = light > .51 ? '#fff1c0' : d === 1 ? '#ffbc6e' : '#ff903f';
                    ctx.fillRect(mx - diameter / 2, my - diameter / 2, diameter, diameter);
                }
            }
        glow(0, 0, 28, k * .8);
        ctx.restore();
        ctx.save();
        ctx.translate(x, y);
        apertureGlow(k);
        ctx.restore();
    }
    function random() { seed = (Math.imul(1664525, seed) + 1013904223) >>> 0; return seed / 4294967296; }
    // Assign once at emission, independently of the trajectory random stream.
    let colorSeed = 5987;
    function greenSpark() {
        colorSeed = (Math.imul(1664525, colorSeed) + 1013904223) >>> 0;
        return colorSeed < .2 * 4294967296;
    }
    const flameStops = [[0, '#acffea'], [.07, '#30ffd6'], [.23, '#00f7b7a0'], [.54, '#00cbb031'], [1, '#00baff00']];
    function glow(x, y, r, k, copper = false) {
        if (k <= 0)
            return;
        let g = ctx.createRadialGradient(x, y, 0, x, y, r);
        for (let [t, c] of copper ? flameStops : [[0, '#fffde4'], [.07, '#ffbd64'], [.23, '#ff6510a0'], [.54, '#ff430031'], [1, '#ff390000']])
            g.addColorStop(t, c);
        ctx.globalAlpha = Math.min(1, k);
        ctx.fillStyle = g;
        ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
    }
    function line(x, y, X, Y, w, c, k) {
        if (k <= 0 || w <= 0)
            return;
        ctx.globalAlpha = Math.min(1, k);
        ctx.strokeStyle = c;
        ctx.lineWidth = w;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(X, Y);
        ctx.stroke();
    }
    function beam(x, y, X, Y, k) {
        for (let [w, c, alpha] of [[21, '#ff4000', .045], [10, '#ff5200', .11], [5, '#ff6000', .31], [2.4, '#ff8528', .75], [.95, '#fff8ce', 1]])
            line(x, y, X, Y, w * p['Beam width'], c, k * alpha);
    }
    function impact(h, k, dt, arrival = 0) {
        // Split luminous output between spark population and per-spark light.
        // Their product tracks beam power linearly. Keep the old peak at default brightness.
        const peak = .70 * 1.09, energy = k * h.coverage * p.Scintillation / 1.10;
        if (energy <= 0)
            return;
        const fine = h.id >= 6;
        const density = Math.sqrt(energy * peak) * (fine ? .92 : 1), gain = .79 * density / peak;
        const reach = fine ? .46 : 1;
        // Distribute the thermal bloom across the actual illuminated bevels.
        let cx = 0, cy = 0;
        for (const a of h.samples) {
            const x = a.x + .5 * a.u, y = a.y + .5 * a.v;
            cx += x * a.weight;
            cy += y * a.weight;
            const f = k * p.Scintillation * a.weight * (1 + .12 * Math.sin(64 * time + x * .53 + y * .38));
            const radius = 42 * Math.sqrt(a.heat), g = ctx.createRadialGradient(x, y, 0, x, y, radius);
            g.addColorStop(0, '#ffce63');
            g.addColorStop(.13, '#ff8112ce');
            g.addColorStop(.43, '#ff49065c');
            g.addColorStop(1, '#ff340000');
            ctx.fillStyle = g;
            ctx.globalAlpha = Math.min(1, .34 * f);
            ctx.fillRect(x - radius, y - radius, 2 * radius, 2 * radius);
            line(a.x, a.y, a.x + a.u, a.y + a.v, 8, '#ff630a', .53 * f);
            line(a.x, a.y, a.x + a.u, a.y + a.v, 4, '#ffbf32', .92 * f);
            line(a.x, a.y, a.x + a.u, a.y + a.v, 1.65, '#fff8c4', 1.6 * f);
        }
        cx /= h.total;
        cy /= h.total;
        ctx.save();
        ctx.translate(cx, cy);
        ctx.scale(1, .042);
        glow(0, 0, 149 * reach, .85 * energy);
        ctx.restore();
        // Fire the particle jets as the incoming crest reaches the contact point.
        const crest = phaseAt(arrival);
        const blast = lastGlyph !== h.id || crest > burst;
        if (blast) {
            burst = crest;
            const jets = 13 + Math.floor(random() * 8);
            for (let j = 0; j < jets; j++) {
                const { x, y, reflection, normal, u, v } = strike(h);
                const axis = j === 0 ? reflection : j === 1 ? normal : random() * Math.PI * 2;
                const velocity = reach * (940 + random() * 1230), amount = Math.floor((14 + random() * 23) * density * p.Scattering + random());
                for (let n = 0; n < amount; n++) {
                    const angle = axis + (random() - .5) * .48, speed = velocity * (.33 + .67 * random()), life = .09 + .20 * random();
                    launchSpark({ green: greenSpark(), x: x + u * (random() - .5), y: y + v * (random() - .5), gain, u: speed * Math.cos(angle), v: speed * Math.sin(angle), life, max: life, w: .35 + 1.07 * random(), jet: true });
                }
            }
        }
        lastGlyph = h.id;
        const { x, y, reflection } = strike(h);
        const length = 75 * p.Deflection * reach;
        for (let i = 0; i < 12 && length; i++) {
            const u = Math.cos(reflection) * length / 12, v = Math.sin(reflection) * length / 12;
            beam(x + i * u, y + i * v, x + (i + 1) * u, y + (i + 1) * v, energy * p.Deflection * .36 * (1 - i / 12) ** 2);
        }
        let count = Math.floor((dt * 3450) * density * p.Scattering + random());
        for (let i = 0; i < count; i++) {
            const { x, y, normal, reflection } = strike(h);
            let a = random() < .37 ? reflection + (random() - .5) * .95 : random() < .55 ? normal + (random() - .5) * 3.3 : random() * 6.283;
            let speed = reach * (220 + random() ** 1.65 * 1560), life = .09 + random() * .32;
            launchSpark({ green: greenSpark(), x, y, gain, u: speed * Math.cos(a), v: speed * Math.sin(a), life, max: life, w: .4 + random() * 1.2 });
        }
    }
    // Acceleration stays perpendicular to the launch direction, fixed in world space.
    let bendSeed = 98371;
    function launchSpark(s) {
        bendSeed = (Math.imul(bendSeed, 1664525) + 1013904223) >>> 0;
        const pick = bendSeed / 4294967296;
        const bend = (pick < .5 ? -1 : 1) * (.14 + .20 * Math.abs(2 * pick - 1));
        const k = s.jet ? 3.4 / Math.expm1(3.4 * s.max) : 1 / s.max;
        s.ax = -s.v * bend * k;
        s.ay = s.u * bend * k + 105;
        sparks.push(s);
    }
    function advanceSpark(s, dt) {
        // Exact integration of constant acceleration with linear drag for the burst jets.
        const drag = s.jet ? Math.exp(-3.4 * dt) : 1;
        const step = s.jet ? (1 - drag) / 3.4 : dt;
        const offset = s.jet ? (dt - step) / 3.4 : dt * dt * .5;
        s.x += s.u * step + s.ax * offset;
        s.y += s.v * step + s.ay * offset;
        s.u = s.u * drag + s.ax * step;
        s.v = s.v * drag + s.ay * step;
        s.life -= dt;
    }
    let last = 0;
    let dragId = null;
    function draw(now) {
        let dt = Math.min(.035, (now - last) / 1000);
        last = now;
        ctx.clearRect(-offset / scale, 0, canvas.width / dpr / scale + 2, canvas.height / dpr / scale + 2);
        ctx.globalCompositeOperation = 'lighter';
        time += dt;
        const clock = time;
        shine(clock);
        const strength = p.Brightness * emitter(clock);
        if (source && aim) {
            travel += dt * p['Flow speed'];
            const hit = contact(aim);
            transmit(clock, strength, dt);
            const travelToHit = pathLength;
            if (hit) {
                impact(hit, p['Beam width'] ? strength * atDistance(travelToHit) : 0, dt, travel - travelToHit / speed);
            }
            else
                lastGlyph = -1;
        }
        if (!aim)
            lastGlyph = -1;
        sparks = sparks.filter(s => s.life > 0).slice(-1300);
        const greens = [];
        for (let s of sparks) {
            let r = s.life / s.max, x = s.x, y = s.y;
            advanceSpark(s, Math.min(dt, s.life));
            if (s.jet) {
                x = s.x - s.u * .009 * r;
                y = s.y - s.v * .009 * r;
            }
            if (s.green) {
                greens.push({ s, x, y, r });
                continue;
            }
            paintSpark(s, x, y, r, false);
        }
        // Draw cool streaks over the warm light so overlapping colors don't add to yellow.
        if (greens.length) {
            ctx.save();
            ctx.globalCompositeOperation = 'source-over';
            for (const { s, x, y, r } of greens)
                paintSpark(s, x, y, r, true);
            ctx.restore();
        }
        frame = requestAnimationFrame(draw);
    }
    function paintSpark(s, x, y, r, green) {
        if (s.jet && r > .35 && Math.sin(s.life * 125 + s.u * .057) > .72) {
            const flash = r * 1.10 * s.gain;
            glow(s.x, s.y, 9 * s.w, flash, green);
            line(s.x - 5 * r, s.y, s.x + 5 * r, s.y, .9, green ? '#adffed' : '#fff9dc', flash);
        }
        line(x, y, s.x, s.y, s.w * 2.5, green ? '#00b89e' : '#ff5100', r * .38 * s.gain);
        line(x, y, s.x, s.y, s.w, green ? (r > .68 ? '#51ffce' : '#00edb9') : (r > .68 ? '#fff2b2' : '#ff9a38'), green ? Math.sqrt(r) * s.gain : r * s.gain);
        if (s.w > 1.25)
            glow(s.x, s.y, 5, .55 * r * s.gain, green);
    }
    let frame = 0;
    function wake() {
        if (!frame)
            frame = requestAnimationFrame(draw);
    }
    function point(e) { const bounds = host.getBoundingClientRect(); return [(e.clientX - bounds.left - offset) / scale, (e.clientY - bounds.top) / scale]; }
    function activate(n) {
        source = n;
        aim = null;
        travel = 0;
        sparks = [];
        lastGlyph = -1;
        burst = 0;
        shell.style.cursor = n ? 'crosshair' : '';
    }
    function endDrag() {
        if (dragId === null)
            return;
        const id = dragId;
        dragId = null;
        activate(null);
        if (shell.hasPointerCapture(id))
            shell.releasePointerCapture(id);
    }
    const interactive = 'button,a,input,select,textarea,summary,dialog,[role="button"],[role="menu"],[role="dialog"],[contenteditable],.home-projects,.home-art-credit';
    function canAim(event) {
        return !document.hidden && !reduced.matches &&
            shell.contains(event.target) && !event.target.closest(interactive) && !document.querySelector('dialog[open]');
    }
    shell.addEventListener('pointerdown', e => {
        if (dragId !== null || e.button !== 0 || !e.isPrimary || !canAim(e))
            return;
        const n = snap(point(e));
        if (!n)
            return;
        shell.setPointerCapture(e.pointerId);
        dragId = e.pointerId;
        activate(n);
        e.preventDefault();
    }, { signal });
    shell.addEventListener('pointermove', e => {
        if (dragId === null) {
            shell.style.cursor = canAim(e) && snap(point(e)) ? 'pointer' : '';
            return;
        }
        if (e.pointerId !== dragId)
            return;
        if (!(e.buttons & 1)) {
            endDrag();
            return;
        }
        aim = point(e);
    }, { signal });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
        shell.addEventListener(type, e => {
            if (e.pointerId === dragId)
                endDrag();
        }, { signal });
    }
    shell.addEventListener('pointerleave', () => {
        if (dragId === null)
            shell.style.cursor = '';
    }, { signal });
    window.addEventListener('blur', endDrag, { signal });
    function visibility() {
        cancelAnimationFrame(frame);
        frame = 0;
        if (document.hidden || reduced.matches) {
            endDrag();
            shell.style.cursor = '';
            canvas.hidden = shadesLayer.hidden = true;
        }
        else {
            canvas.hidden = shadesLayer.hidden = false;
            last = performance.now();
            wake();
        }
    }
    document.addEventListener('visibilitychange', visibility, { signal });
    reduced.addEventListener('change', visibility, { signal });
    visibility();
    return () => {
        endDrag();
        controller.abort();
        cancelAnimationFrame(frame);
        shell.style.cursor = '';
        layer.remove();
        host.classList.remove('home-art-ready');
    };
}

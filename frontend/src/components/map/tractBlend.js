/**
 * A slight gradient where two census tracts meet.
 *
 * A tract has one estimate and one color, but the air does not change at its
 * border. So a narrow strip on either side runs from one color into the other.
 * Farther in, a tract keeps its own color, and nothing else is softened: roads,
 * water, borders, names and the edge of the state stay sharp.
 *
 * How: the tracts are drawn first, alone on the empty canvas. One layer takes
 * that picture off the canvas and softens it. Land and roads follow, and then the
 * second layer lays the soft colors over them, exactly as strong as the tracts
 * were drawn. Without the two layers "tract-fill" goes back to its place above
 * the roads, and the map looks as if this file did not exist.
 */
const FILL = "tract-fill";
const TAKE = "tract-blend-take";
const SHOW = "tract-blend-show";

/**
 * How far the colors run into each other (the standard deviation, in CSS pixels),
 * by zoom: little from far away, or a small tract would lose its color to its neighbors.
 */
const SOFTNESS = [[5, 1.5], [8, 1.7], [9, 2.2], [11, 4.5], [13, 8]];
// Above this, half as many pixels each way are enough to blur with.
const COARSE_FROM = 3.6;
const MAX_TAPS = 7;
const PICKED = 0.8; // TRACT_STRENGTH in tractColors.js: 0.7 at rest, 0.92 and more when picked

export function softness(zoom) {
  const i = SOFTNESS.findIndex(([z]) => z >= zoom);
  if (i === 0) return SOFTNESS[0][1];
  if (i < 0) return SOFTNESS.at(-1)[1];
  const [[z0, s0], [z1, s1]] = [SOFTNESS[i - 1], SOFTNESS[i]];
  return s0 + ((zoom - z0) / (z1 - z0)) * (s1 - s0);
}

/**
 * [distance, weight] of the samples of a blur, one side, in pixels: the middle one,
 * then one sample between every two neighbors, which the chip averages for free.
 */
export function blurTaps(sigma) {
  const weight = (i) => Math.exp(-(i * i) / (2 * sigma * sigma));
  const taps = [[0, 1]];
  for (let i = 1; i <= 3 * sigma && taps.length < MAX_TAPS; i += 2) {
    const [a, b] = [weight(i), weight(i + 1)];
    taps.push([i + b / (a + b), a + b]);
  }
  const total = taps.reduce((sum, [d, w]) => sum + (d ? 2 * w : w), 0);
  return taps.map(([d, w]) => [d, w / total]);
}

const VERTEX = `#version 300 es
in vec2 corner;
out vec2 uv;
void main() { uv = corner; gl_Position = vec4(corner * 2.0 - 1.0, 0.0, 1.0); }`;

// Colors come with their strength multiplied in, so places without a tract count for nothing.
const SHRINK = `#version 300 es
precision highp float;
uniform sampler2D tracts;
uniform vec2 fit;
uniform vec2 quarter;
in vec2 uv;
out vec4 color;
void main() {
  vec2 at = uv * fit;
  vec2 other = vec2(quarter.x, -quarter.y);
  color = 0.25 * (texture(tracts, at + quarter) + texture(tracts, at - quarter)
    + texture(tracts, at + other) + texture(tracts, at - other));
}`;

const BLUR = `#version 300 es
precision highp float;
uniform sampler2D image;
uniform vec2 pixel;
uniform vec2 taps[${MAX_TAPS}];
uniform int count;
in vec2 uv;
out vec4 color;
void main() {
  color = texture(image, uv) * taps[0].y;
  for (int i = 1; i < count; i++) {
    vec2 step = pixel * taps[i].x;
    color += (texture(image, uv + step) + texture(image, uv - step)) * taps[i].y;
  }
}`;

// The strength is the tract's own, so its outer edge stays sharp. Two kinds keep
// their exact color: a tract the visitor points at or has selected (drawn
// stronger than the rest), and a speck with hardly any tract around it.
const LAY = `#version 300 es
precision highp float;
uniform sampler2D tracts;
uniform sampler2D soft;
uniform vec2 unit;
out vec4 color;
void main() {
  vec4 own = texelFetch(tracts, ivec2(gl_FragCoord.xy), 0);
  if (own.a == 0.0) discard;
  vec4 around = texture(soft, gl_FragCoord.xy * unit);
  vec3 blend = around.rgb / max(around.a, 0.004) * own.a;
  float share = own.a > ${PICKED} ? 0.0 : smoothstep(0.1, 0.35, around.a / own.a);
  color = vec4(mix(own.rgb, blend, share), own.a);
}`;

function program(gl, fragment) {
  const p = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, fragment]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(p, shader);
    gl.deleteShader(shader);
  }
  gl.bindAttribLocation(p, 0, "corner");
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || "no program");
  const at = {};
  for (let i = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS) - 1; i >= 0; i--) {
    const name = gl.getActiveUniform(p, i).name.replace("[0]", "");
    at[name] = gl.getUniformLocation(p, name);
  }
  return { p, at };
}

/** The drawing itself: `take` before the ground is drawn, `lay` after it, `free` at the end. */
function painter(gl) {
  const shrink = program(gl, SHRINK);
  const blur = program(gl, BLUR);
  const lay = program(gl, LAY);
  const vao = gl.createVertexArray();
  const corners = gl.createBuffer();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER, corners);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 2, 0, 0, 2]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.bindVertexArray(null);

  const images = [];
  const image = (filter) => {
    const texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    const it = { texture, target: null, w: 0, h: 0 };
    images.push(it);
    return it;
  };
  /** Gives an image its size; `drawn` ones can be drawn into. */
  const size = (it, w, h, drawn) => {
    if (it.w === w && it.h === h) return;
    gl.bindTexture(gl.TEXTURE_2D, it.texture);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    if (drawn && !it.target) {
      it.target = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, it.target);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, it.texture, 0);
    }
    if (drawn) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, it.target);
      if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) throw new Error("no framebuffer");
    }
    it.w = w;
    it.h = h;
  };
  const tracts = image(gl.LINEAR);
  const small = [0, 1].map(() => [image(gl.LINEAR), image(gl.LINEAR)]); // fine and coarse
  let soft = null; // the finished image, and how the canvas maps onto it

  const use = ({ p }, unit, it) => {
    gl.useProgram(p);
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, it.texture);
  };
  const into = (it) => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, it.target);
    gl.viewport(0, 0, it.w, it.h);
  };
  const paint = () => {
    gl.bindVertexArray(vao);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.bindVertexArray(null);
  };
  // The chip keeps an error to itself until asked, and the map could be without
  // colors for good. Asking is slow, so only the first time.
  const checked = (fn) => {
    let done = false;
    return (...args) => {
      for (let i = 0; !done && i < 9 && gl.getError(); i++); // the engine's own, if any
      fn(...args);
      const error = done ? 0 : gl.getError();
      if (error) throw new Error(`graphics error ${error}`);
      done = true;
    };
  };

  return {
    take: checked((sigma, ratio) => {
      const [w, h] = [gl.drawingBufferWidth, gl.drawingBufferHeight];
      [gl.BLEND, gl.DEPTH_TEST, gl.STENCIL_TEST, gl.SCISSOR_TEST, gl.CULL_FACE].forEach((x) => gl.disable(x));
      gl.colorMask(true, true, true, true);
      gl.activeTexture(gl.TEXTURE0);
      size(tracts, w, h, true);
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, null);
      gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, tracts.target);
      gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);

      const coarse = sigma > COARSE_FROM ? 1 : 0;
      const n = Math.max(1, Math.round(ratio)) * (coarse + 1); // canvas pixels per pixel of the small image, each way
      const [a, b] = small[coarse];
      const [sw, sh] = [Math.ceil(w / n), Math.ceil(h / n)];
      size(a, sw, sh, true);
      size(b, sw, sh, true);

      into(a);
      use(shrink, 0, tracts);
      gl.uniform1i(shrink.at.tracts, 0);
      gl.uniform2f(shrink.at.fit, (sw * n) / w, (sh * n) / h);
      gl.uniform2f(shrink.at.quarter, n / 4 / w, n / 4 / h);
      paint();

      const s = (sigma * ratio) / n;
      const taps = blurTaps(Math.sqrt(Math.max(0.2, s * s - 0.25))); // shrinking and stretching blur a little too
      use(blur, 0, a);
      gl.uniform1i(blur.at.image, 0);
      gl.uniform2fv(blur.at.taps, taps.flat());
      gl.uniform1i(blur.at.count, taps.length);
      into(b);
      gl.uniform2f(blur.at.pixel, 1 / sw, 0);
      paint();
      into(a);
      gl.bindTexture(gl.TEXTURE_2D, b.texture);
      gl.uniform2f(blur.at.pixel, 0, 1 / sh);
      paint();

      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, w, h);
      soft = { image: a, unit: [1 / (sw * n), 1 / (sh * n)] };
    }),
    lay: checked(() => {
      gl.disable(gl.DEPTH_TEST);
      gl.enable(gl.BLEND);
      gl.blendEquation(gl.FUNC_ADD);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      use(lay, 0, tracts);
      use(lay, 1, soft.image);
      gl.uniform1i(lay.at.tracts, 0);
      gl.uniform1i(lay.at.soft, 1);
      gl.uniform2f(lay.at.unit, ...soft.unit);
      paint();
    }),
    free() {
      images.forEach((it) => { gl.deleteTexture(it.texture); gl.deleteFramebuffer(it.target); });
      [shrink, blur, lay].forEach(({ p }) => gl.deleteProgram(p));
      gl.deleteBuffer(corners);
      gl.deleteVertexArray(vao);
    },
  };
}

// Fewer than 25 pictures a second, over this many pictures of a moving map: too slow.
const SLOW_MS = 40;
const SLOW_SAMPLE = 45;

/** A function to give the time each picture took; true once they take too long. */
export function slowWatch() {
  let times = [];
  return (ms) => {
    times.push(ms);
    if (times.length < SLOW_SAMPLE) return false;
    const middle = times.sort((a, b) => a - b)[times.length >> 1];
    times = [];
    return middle > SLOW_MS;
  };
}

let tooSlow = false; // for as long as the page is open

/**
 * Adds the gradient to a map whose style has just loaded. The map stays as it is
 * without WebGL2, and goes back to that if the drawing fails or slows it down.
 */
export function blendTracts(map) {
  if (tooSlow || !map.getCanvas().getContext("webgl2")?.getContextAttributes()?.alpha) return;
  const order = map.getLayersOrder();
  const above = order[order.indexOf(FILL) + 1];
  const isSlow = slowWatch();
  let draw = null;
  let taken = false; // the soft colors of this picture are ready
  let failed = false;
  let on = true;

  const stop = () => {
    if (!on) return;
    on = false;
    if (!map.style) return; // the map is gone
    map.moveLayer(FILL, above);
    map.removeLayer(TAKE);
    map.removeLayer(SHOW);
  };
  // Until the browser is ready for the next picture. The time until the map draws
  // again would say little: it draws only as often as a visitor moves it.
  const time = () => {
    const start = performance.now();
    requestAnimationFrame(() => {
      if (!on || !isSlow(performance.now() - start)) return;
      tooSlow = true;
      stop();
    });
  };
  // Graphics settings may be changed only in here: the engine puts its own back afterwards.
  const drawing = (fn) => (gl) => {
    if (!on || failed) return;
    try {
      draw ??= painter(gl);
      fn();
    } catch (e) {
      if (gl.isContextLost()) return; // the event for that is on its way
      failed = true;
      console.warn("Map: no gradient between tracts:", e?.message);
      setTimeout(stop); // not while the engine is drawing
    }
  };

  map.addLayer({
    id: SHOW, type: "custom",
    render: drawing(() => {
      if (taken) draw.lay();
      taken = false;
    }),
    onRemove: () => draw?.free(),
  }, above);
  // "3d" makes the engine draw everything above this layer in order. It would
  // otherwise paint land and water first, and they would hide the tracts.
  map.addLayer({
    id: TAKE, type: "custom", renderingMode: "3d",
    render: drawing(() => {
      if (map.getPaintProperty(FILL, "fill-opacity") === 0) return;
      const { width, style } = map.getCanvas();
      const ratio = width / parseFloat(style.width) || map.getPixelRatio(); // of a very large map the engine draws fewer pixels
      draw.take(softness(map.getZoom()), ratio);
      taken = true;
      if (map.isMoving()) time();
    }),
  }, order[0]);
  map.moveLayer(FILL, TAKE);

  // The engine cannot bring these layers back after a lost graphics context, so
  // they go before it saves its style. The next style.load adds them again.
  map.getCanvasContainer().addEventListener("webglcontextlost", stop, { capture: true, once: true });
}

/* Plays a saved studio clip in the app (docs/animation_studio_plan.md, step 6).
   It reads the clip's timing file (/media/lab/editor/export/<id>.json) and its sprite sheet pages, then draws the
   sprites on a canvas for as long as each one shows. Any page can use it:

     const clip = await DieterClip.load("clip-1");
     clip.play(canvas);                       // plays it once, or loops, as the clip says
     clip.play(canvas, { loop: true });       // force a loop (e.g. an idle blink)
     clip.stop();

   play() returns a promise that resolves when a "once" clip ends. */
(function () {
  function pageImage(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error("Could not load " + url));
      img.src = url;
    });
  }

  async function load(clipId, base = "/media/lab/editor/export") {
    const res = await fetch(`${base}/${clipId}.json`, { cache: "no-store" });
    if (!res.ok) throw new Error("Clip not available");
    const timing = await res.json();
    const pages = await Promise.all(timing.sheets.map(pageImage));
    return new Clip(timing, pages);
  }

  class Clip {
    constructor(timing, pages) {
      this.timing = timing;
      this.pages = pages;
      this.sequence = timing.sequence;
      this.timer = null;
    }

    draw(ctx, index) {
      const s = this.sequence[index], size = this.timing.frame_size;
      ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
      ctx.drawImage(this.pages[s.page], s.x, s.y, size, size, 0, 0, ctx.canvas.width, ctx.canvas.height);
    }

    play(canvas, options = {}) {
      this.stop();
      const ctx = canvas.getContext("2d");
      const loop = options.loop !== undefined ? options.loop : this.timing.loops;
      const speed = options.speed || 1;
      return new Promise((resolve) => {
        let at = 0;
        const next = () => {
          this.draw(ctx, at);
          const wait = this.sequence[at].ms / speed;
          at += 1;
          if (at >= this.sequence.length) {
            if (!loop) { this.timer = setTimeout(() => { this.timer = null; resolve(); }, wait); return; }
            at = 0;
          }
          this.timer = setTimeout(next, wait);
        };
        this.resolve = resolve;
        next();
      });
    }

    stop() {
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      if (this.resolve) { this.resolve(); this.resolve = null; }
    }
  }

  window.DieterClip = { load };
})();

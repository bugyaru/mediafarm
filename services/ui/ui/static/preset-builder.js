/* Визуальный конструктор пресетов (Alpine).
   Модель = источник истины; скрытое поле spec заполняется на submit (htmx:configRequest).
   Вкладка JSON синхронизируется в обе стороны: "в JSON" перегенерирует текст,
   "применить к форме" парсит текст в модель. */

const PB_TYPES = ["acquire", "probe", "transcode", "thumbnail", "verify", "publish", "notify", "exec"];
const PB_LABELS = {
  acquire: "Захват", probe: "Проб", transcode: "Транскод", thumbnail: "Превью",
  verify: "Проверка", publish: "Публикация", notify: "Уведомление", exec: "Команда (exec)",
};
const PB_DEFAULTS = {
  hwaccel: "auto", mode: "staged", fallback_to_cpu: true, resume: true,
  v_rc: "vbr", v_pix_fmt: "yuv420p", v_preset: "p5", s_mode: "fit", deinterlace: "auto",
  on_conflict: "skip", a_codec: "aac", a_bitrate: "192k", a_loudnorm: "off", a_map: "0:a?",
};
// поля модели шага, которые «съедаются» формой (остальное храним в _extra как есть)
const PB_CONSUMED = new Set(["id", "type", "suffix", "engine", "hwaccel", "fallback_to_cpu", "mode", "resume",
  "video", "scale", "audio", "container", "deinterlace", "extra_in", "extra_out", "checks", "at", "url",
  "storage", "path", "on_conflict", "cmd", "app", "input_cmd", "filters_cmd", "output_cmd", "env",
  "out_name", "out_ext", "out_glob", "stdout_file"]);

function pbStep(type) {
  return {
    _k: Math.random(),
    type: type || "transcode", suffix: "",
    engine: "", hwaccel: PB_DEFAULTS.hwaccel, fallback_to_cpu: true,
    mode: PB_DEFAULTS.mode, resume: true,
    // transcode.video
    v_codec: "h264_nvenc", v_cpu_codec: "libx264", v_rc: "vbr", v_bitrate: "6M",
    v_maxrate: "", v_bufsize: "", v_cq: "", v_preset: "p5", v_profile: "",
    v_gop: "50", v_bframes: "2", v_pix_fmt: "yuv420p", v_copy: false,
    // transcode.scale / audio / прочее
    s_width: "1920", s_height: "1080", s_mode: "fit",
    audio: [], container: "", deinterlace: "auto",
    extra_in: "", extra_out: "",
    checks: "", at: "", url: "",
    storage: "", path: "", on_conflict: "skip",
    cmd: "", app: "", input_cmd: "", filters_cmd: "", output_cmd: "", env: "",
    out_name: "", out_ext: "", out_glob: "", stdout_file: "",
    _extra: {},
  };
}

function presetBuilder(cfg) {
  return {
    cfg,
    types: PB_TYPES,
    labels: PB_LABELS,
    storageNames: (cfg.storages || []).map(s => ({ name: s.name || s })),
    tab: "visual",
    json: "",
    jsonEdited: false,
    err: "",
    ok: "",
    preview: "",
    p: {
      name: "", version: "1", description: "",
      requires_gpu: false, gpu_sessions: "1", cpu_cost: "1", max_attempts: "3", timeout_s: "",
      cleanup_registry: false, cleanup_storage: false,
      selector: "", steps: [pbStep("probe"), pbStep("transcode"), pbStep("publish")],
    },

    /* ---------------- инициализация ---------------- */
    init() {
      // шаблон нового пресета сразу валиден: publish с реальным хранилищем и путём
      const pub = this.p.steps.find(s => s.type === "publish");
      if (pub && !pub.storage) {
        const names = (this.cfg.storages || []).map(s => s.name);
        pub.storage = names.includes("out") ? "out" : (names[0] || "out");
        pub.path = pub.path || "{yyyy}/{mm}/{asset.stem}.mp4";
      }
      if (this.cfg.initial) {
        try { this.fromJson(this.cfg.initial, true); this.tab = "visual"; } catch (e) { this.fail(e.message); }
      } else {
        this.refreshJson();
      }
      // без нативного required: сообщение о пустом имени даёт единый механизм (editSpec -> тост)
      const nameInp = this.$el && this.$el.querySelector && this.$el.querySelector('input[name="_name"]');
      if (nameInp) nameInp.removeAttribute("required");
    },

    /* ---------------- сериализация модель -> spec ---------------- */
    num(v) { const n = parseInt(v, 10); return Number.isNaN(n) ? null : n; },
    lines(s) { return (s || "").split(/\n/).map(x => x.trim()).filter(Boolean); },
    commas(s) { return (s || "").split(/[,\n]/).map(x => x.trim()).filter(Boolean); },
    kv(s) {
      const out = {};
      (s || "").split(/\n/).forEach(row => {
        const i = row.indexOf("=");
        if (i > 0) out[row.slice(0, i).trim()] = row.slice(i + 1).trim();
      });
      return out;
    },
    put(obj, key, val, def) {          // добавить только если значение отличается от дефолта
      if (val !== def && val !== null && val !== "" && !(Array.isArray(val) && !val.length)) obj[key] = val;
    },

    buildSpec() {
      const p = this.p;
      if (!p.name.trim()) throw new Error("укажите имя пресета");
      if (!p.steps.length) throw new Error("добавьте хотя бы один шаг");
      if (p.cleanup_storage && !p.cleanup_registry)
        throw new Error("«удаление из хранилища» доступно только вместе с «удалением из реестра»");
      const spec = {
        name: p.name.trim(),
        version: this.num(p.version) || 1,
        requires_gpu: !!p.requires_gpu,
        gpu_sessions: this.num(p.gpu_sessions) ?? 1,
        cpu_cost: this.num(p.cpu_cost) ?? 1,
        max_attempts: this.num(p.max_attempts) ?? 3,
        steps: [],
      };
      if (!spec.requires_gpu) delete spec.gpu_sessions;
      if (p.cleanup_registry) spec.cleanup_registry = true;
      if (p.cleanup_storage) spec.cleanup_storage = true;
      if (p.description.trim()) spec.description = p.description.trim();
      const to = this.num(p.timeout_s); if (to) spec.timeout_s = to;
      const sel = this.kv(p.selector); if (Object.keys(sel).length) spec.selector = sel;

      p.steps.forEach((s, idx) => {
        const step = Object.assign({}, s._extra || {});
        const id = s.type === "exec" && s.suffix.trim() ? `exec:${s.suffix.trim()}` : s.type;
        step.id = id;
        this.put(step, "engine", s.engine, "");
        this.put(step, "hwaccel", s.hwaccel, PB_DEFAULTS.hwaccel);
        this.put(step, "fallback_to_cpu", s.fallback_to_cpu, PB_DEFAULTS.fallback_to_cpu);
        this.put(step, "mode", s.mode, PB_DEFAULTS.mode);
        this.put(step, "resume", s.resume, PB_DEFAULTS.resume);

        if (s.type === "transcode") {
          const v = { codec: s.v_codec.trim() };
          ["cpu_codec:libx264", "rc:vbr", "bitrate:6M", "preset:p5", "pix_fmt:yuv420p"]
            .forEach(pair => { const [k, d] = pair.split(":"); this.put(v, k, String(s["v_" + k] ?? "").trim(), d); });
          ["maxrate", "bufsize", "profile"].forEach(k => this.put(v, k, String(s["v_" + k] ?? "").trim(), ""));
          ["cq", "gop", "bframes"].forEach(k => { const n = this.num(s["v_" + k]); if (n !== null) v[k] = n; });
          if (s.v_copy) v.copy = true;
          step.video = v;
          const w = this.num(s.s_width), h = this.num(s.s_height);
          if (w || h) {
            const sc = {}; if (w) sc.width = w; if (h) sc.height = h;
            this.put(sc, "mode", s.s_mode, PB_DEFAULTS.s_mode); step.scale = sc;
          }
          const aud = [];
          (s.audio || []).forEach(a => {
            const t = {};
            this.put(t, "codec", a.codec.trim(), PB_DEFAULTS.a_codec);
            this.put(t, "bitrate", a.bitrate.trim(), PB_DEFAULTS.a_bitrate);
            const ch = this.num(a.channels); if (ch !== null) t.channels = ch;
            const sr = this.num(a.sample_rate); if (sr) t.sample_rate = sr;
            this.put(t, "loudnorm", a.loudnorm, PB_DEFAULTS.a_loudnorm);
            if (a.copy) t.copy = true;
            aud.push(t);
          });
          step.audio = aud;
          this.put(step, "container", s.container.trim(), "");
          this.put(step, "deinterlace", s.deinterlace, PB_DEFAULTS.deinterlace);
          const ei = this.lines(s.extra_in), eo = this.lines(s.extra_out);
          if (ei.length) step.extra_in = ei;
          if (eo.length) step.extra_out = eo;
        }
        if (s.type === "thumbnail" || s.type === "verify") {
          const arr = this.commas(s.at); if (arr.length) step.at = arr;
          const ck = this.commas(s.checks); if (ck.length) step.checks = ck;
        }
        if (s.type === "verify") {
          const ck = this.commas(s.checks); if (ck.length) step.checks = ck;
        }
        if (s.type === "publish") {
          step.storage = s.storage.trim();
          if (s.path.trim()) step.path = s.path.trim();
          this.put(step, "on_conflict", s.on_conflict, PB_DEFAULTS.on_conflict);
        }
        if (s.type === "notify") {
          if (s.url.trim()) step.url = s.url.trim();
        }
        if (s.type === "exec") {
          if (!s.cmd.trim()) throw new Error(`шаг ${idx + 1} (${id}): exec требует команду cmd`);
          step.cmd = s.cmd;
          if (s.app.trim()) step.app = s.app.trim();
          const ic = this.lines(s.input_cmd), fc = this.lines(s.filters_cmd), oc = this.lines(s.output_cmd);
          if (ic.length) step.input_cmd = ic;
          if (fc.length) step.filters_cmd = fc;
          if (oc.length) step.output_cmd = oc;
          const env = this.kv(s.env); if (Object.keys(env).length) step.env = env;
          ["out_name", "out_ext", "out_glob", "stdout_file"].forEach(k => {
            this.put(step, k, String(s[k] ?? "").trim(), "");
          });
          const eo = this.lines(s.extra_out); if (eo.length) step.extra_out = eo;
        }
        spec.steps.push(step);
      });
      return spec;
    },

    refreshJson() {
      try { this.json = JSON.stringify(this.buildSpec(), null, 2); this.err = ""; }
      catch (e) { /* модель может быть неполной — не страшно для превью */ }
    },
    safeJson() {   // для предпросмотра: не бросает
      try { return JSON.stringify(this.buildSpec(), null, 2); }
      catch (e) { return this.json; }
    },

    /* ---------------- JSON -> модель ---------------- */
    fromJson(raw, quiet) {
      const spec = typeof raw === "string" ? JSON.parse(raw) : raw;
      if (!spec || typeof spec !== "object" || !Array.isArray(spec.steps))
        throw new Error("в spec нет массива steps");
      const p = {
        name: spec.name || "", version: String(spec.version ?? 1), description: spec.description || "",
        requires_gpu: !!spec.requires_gpu,
        cleanup_registry: !!spec.cleanup_registry || !!spec.cleanup_storage, cleanup_storage: !!spec.cleanup_storage,
        gpu_sessions: String(spec.gpu_sessions || 1), cpu_cost: String(spec.cpu_cost ?? 1),
        max_attempts: String(spec.max_attempts ?? 3), timeout_s: spec.timeout_s ? String(spec.timeout_s) : "",
        selector: Object.entries(spec.selector || {}).map(([k, v]) => `${k}=${v}`).join("\n"),
        steps: [],
      };
      const topKeys = new Set(["name", "version", "description", "selector", "requires_gpu",
        "gpu_sessions", "cpu_cost", "max_attempts", "timeout_s",
        "cleanup_registry", "cleanup_storage", "steps"]);
      spec.steps.forEach(s => {
        const [type, suffix] = String(s.id || "probe").split(":", 2);
        const st = pbStep(type);
        st.suffix = suffix || "";
        ["engine", "hwaccel", "mode", "storage", "path", "on_conflict", "container",
          "deinterlace", "url", "cmd", "app", "out_name", "out_ext", "out_glob", "stdout_file"]
          .forEach(k => { if (s[k] !== undefined && s[k] !== null) st[k] = String(s[k]); });
        if (s.fallback_to_cpu !== undefined) st.fallback_to_cpu = !!s.fallback_to_cpu;
        if (s.resume !== undefined) st.resume = !!s.resume;
        if (s.video) {
          const v = s.video;
          if (v.codec) st.v_codec = v.codec;
          if (v.cpu_codec) st.v_cpu_codec = v.cpu_codec;
          if (v.rc) st.v_rc = v.rc;
          if (v.bitrate !== undefined) st.v_bitrate = v.bitrate ?? "";
          if (v.maxrate !== undefined) st.v_maxrate = v.maxrate ?? "";
          if (v.bufsize !== undefined) st.v_bufsize = v.bufsize ?? "";
          if (v.cq != null) st.v_cq = String(v.cq);
          if (v.preset) st.v_preset = v.preset;
          if (v.profile) st.v_profile = v.profile;
          if (v.gop != null) st.v_gop = String(v.gop);
          if (v.bframes != null) st.v_bframes = String(v.bframes);
          if (v.pix_fmt) st.v_pix_fmt = v.pix_fmt;
          st.v_copy = !!v.copy;
        }
        if (s.scale) {
          st.s_width = s.scale.width ? String(s.scale.width) : "";
          st.s_height = s.scale.height ? String(s.scale.height) : "";
          if (s.scale.mode) st.s_mode = s.scale.mode;
        }
        st.audio = (s.audio || []).map(a => ({
          _k: Math.random(),
          codec: a.codec || PB_DEFAULTS.a_codec, bitrate: a.bitrate || PB_DEFAULTS.a_bitrate,
          channels: a.channels != null ? String(a.channels) : "",
          sample_rate: a.sample_rate != null ? String(a.sample_rate) : "",
          loudnorm: a.loudnorm || PB_DEFAULTS.a_loudnorm, copy: !!a.copy,
        }));
        const join = (v, sep) => Array.isArray(v) ? v.join(sep) : (v == null ? "" : String(v));
        st.extra_in = join(s.extra_in, "\n");
        st.extra_out = join(s.extra_out, "\n");
        st.checks = join(s.checks, ", ");
        st.at = join(s.at, ", ");
        st.input_cmd = join(s.input_cmd, "\n");
        st.filters_cmd = join(s.filters_cmd, "\n");
        st.output_cmd = join(s.output_cmd, "\n");
        st.env = Object.entries(s.env || {}).map(([k, v]) => `${k}=${v}`).join("\n");
        st.selector = undefined; // шаг не содержит selector
        st._extra = {};
        Object.entries(s).forEach(([k, v]) => { if (!PB_CONSUMED.has(k)) st._extra[k] = v; });
        p.steps.push(st);
      });
      // неизвестные поля верхнего уровня теряем? — сохраняем в cfg._topExtra для обратной вставки
      const topExtra = {};
      Object.entries(spec).forEach(([k, v]) => { if (!topKeys.has(k)) topExtra[k] = v; });
      this._topExtra = topExtra;
      this.p = p;
      if (!quiet) { this.jsonEdited = false; this.ok = "Форма обновлена из JSON"; }
      return p;
    },

    /* ---------------- действия формы ---------------- */
    fail(msg) {           // единый механизм обратной связи — тост (как во всём интерфейсе)
      this.err = msg;
      if (window.mfToast) window.mfToast("err", msg);
    },
    refreshPreview() {
      try { this.preview = JSON.stringify(this.buildSpecFinal(), null, 2); this.err = ""; this.ok = "Локально собирается валидный JSON — сервер проверит глубже."; }
      catch (e) { this.preview = ""; this.fail(e.message); }
    },
    buildSpecFinal() {
      const spec = this.buildSpec();
      return Object.assign({}, this._topExtra || {}, spec);
    },
    applyJson() {
      try { this.fromJson(this.json); this.tab = "visual"; this.err = ""; }
      catch (e) { this.fail("JSON: " + e.message); }
    },
    switchTab(t) {
      if (t === this.tab) return;
      if (t === "json") {
        // вкладка открывается всегда: ошибка сборки лишь подсказка, не блокировка
        try { this.json = JSON.stringify(this.buildSpecFinal(), null, 2); this.jsonEdited = false; this.err = ""; }
        catch (e) { this.fail("Черновик JSON собрать не удалось: " + e.message + " — правьте форму или вводите JSON вручную"); }
      }
      if (t === "visual" && this.jsonEdited) {
        try { this.fromJson(this.json, true); this.jsonEdited = false; this.err = ""; }
        catch (e) { this.fail("JSON не разобран: " + e.message + " — форма оставлена как была"); this.tab = "json"; return; }
      }
      this.tab = t;
    },
    editSpec() {          // вызывается из htmx:configRequest
      if (this.tab === "json" && this.jsonEdited) {
        const spec = JSON.parse(this.json);            // бросит при битом JSON — htmx прервётся ошибкой в консоли; поэтому ловим сами
        return JSON.stringify(spec);
      }
      return JSON.stringify(this.buildSpecFinal());
    },
    addStep(type) {
      const s = pbStep(type);
      if (type === "publish") { s.storage = (this.storageNames[0] || {}).name || "out"; s.path = "{yyyy}/{mm}/{asset.stem}.mp4"; }
      this.p.steps.push(s);
    },
    removeStep(i) { this.p.steps.splice(i, 1); },
    moveStep(i, d) {
      const j = i + d; if (j < 0 || j >= this.p.steps.length) return;
      const a = this.p.steps; [a[i], a[j]] = [a[j], a[i]];
    },
    addAudio(i) {
      this.p.steps[i].audio.push({ _k: Math.random(), codec: PB_DEFAULTS.a_codec, bitrate: PB_DEFAULTS.a_bitrate,
        channels: "2", sample_rate: "48000", loudnorm: PB_DEFAULTS.a_loudnorm, copy: false });
    },
    label(t) { return PB_LABELS[t] || t; },
    stepTitle(s) { return s.type === "exec" && s.suffix ? `exec:${s.suffix}` : s.type; },
  };
}

/* подмена скрытого поля spec прямо перед отправкой htmx */
document.addEventListener("htmx:configRequest", function (evt) {
  const elt = evt.detail.elt;
  const form = elt && elt.closest ? elt.closest("form.pb-form") : null;
  if (!form) return;
  const root = form.closest("[x-data]") || form;
  const comp = window.Alpine ? Alpine.$data(root) : null;
  if (!comp || typeof comp.editSpec !== "function") return;
  try {
    evt.detail.parameters.spec = comp.editSpec();
    comp.ok = "Отправляем spec…"; comp.err = "";
  } catch (e) {
    evt.preventDefault();
    comp.err = "Не отправлено: " + e.message;
    if (window.mfToast) window.mfToast("err", "Не сохранено: " + e.message);
  }
});

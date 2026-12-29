// Form editor for workbook catalogs. Loads the catalog as JSON, renders forms,
// saves the whole catalog back (the server validates and writes YAML).
(function () {
  "use strict";

  var root = document.querySelector("[data-editor]");
  if (!root || !window.fetch) return;

  var workbookId = root.getAttribute("data-editor");
  var T = {};
  var state = null;        // catalog data; levels are edited as state._levels (array)
  var baseHash = null;
  var staff = [];          // [username, name] of possible workbook owners
  var locked = {};         // task id -> [answer ids] with saved data
  var origIds = new WeakMap();
  var uids = new WeakMap();
  var uidSeq = 0;
  var openTasks = {};      // uid -> true
  var dirty = false;
  var busy = false;
  var assets = null;       // images of this workbook: [{src, name, size}], null = not loaded
  var assetMsgs = {};      // block uid -> {key, params, kind} (upload status message)
  var MAX_ASSET_BYTES = 5 * 1024 * 1024;

  var LEVEL_COLORS = ["blue", "ochre", "green", "grey", "red"];
  var ANSWER_TYPES = ["text", "short", "checklist", "choice", "date", "table", "image"];
  var HEADER_TYPES = ["short", "text", "date"];
  var BLOCK_TYPES = ["text", "table", "snippet", "steps", "questions", "image", "note"];
  var COLOR_KEYS = ["paper", "card", "ink", "muted", "line", "accent", "accent_hover",
    "accent_soft", "ok", "redo", "hint_bg", "trainer_bg", "bonus_bg"];

  // ------------------------------------------------------------------ helpers

  function t(key, params) {
    var text = T[key] || key;
    Object.keys(params || {}).forEach(function (k) {
      text = text.split("{" + k + "}").join(params[k]);
    });
    return text;
  }

  function uid(obj) {
    if (!uids.has(obj)) uids.set(obj, "u" + (++uidSeq));
    return uids.get(obj);
  }

  function el(tag, attrs) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === "text") node.textContent = v;
      else if (k === "className") node.className = v;
      else node.setAttribute(k, v === true ? "" : v);
    });
    for (var i = 2; i < arguments.length; i++) {
      var child = arguments[i];
      if (child === null || child === undefined || child === false) continue;
      if (Array.isArray(child)) child.forEach(function (c) { if (c) node.appendChild(c); });
      else node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  function getPath(path) {
    return path.split(".").reduce(function (obj, part) {
      return obj === undefined || obj === null ? undefined : obj[part];
    }, state);
  }

  function setPath(path, value) {
    var parts = path.split(".");
    var obj = state;
    for (var i = 0; i < parts.length - 1; i++) {
      var next = parts[i + 1];
      if (obj[parts[i]] === undefined || obj[parts[i]] === null) {
        obj[parts[i]] = /^\d+$/.test(next) ? [] : {};
      }
      obj = obj[parts[i]];
    }
    var last = parts[parts.length - 1];
    if (value === undefined) delete obj[last];
    else obj[last] = value;
  }

  function api(method, url, body) {
    return fetch(url, {
      method: method,
      credentials: "same-origin",
      headers: { "X-Workbook": "1", "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        return { status: response.status, ok: response.ok, data: data };
      });
    });
  }

  function setDirty(value) {
    dirty = value;
    status(dirty ? "unsaved" : null);
  }

  function status(key, params, kind) {
    var box = document.querySelector("[data-editor-status]");
    if (!box) return;
    box.textContent = key ? t(key, params) : "";
    box.className = "editor-status" + (kind ? " is-" + kind : (key === "unsaved" ? " is-dirty" : ""));
  }

  function slug(text) {
    return (text || "").toLowerCase()
      .replace(/ä/g, "ae").replace(/ö/g, "oe").replace(/ü/g, "ue").replace(/ß/g, "ss")
      .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
  }

  function uniqueId(base, taken) {
    var id = base || "item";
    var n = 1;
    while (taken.indexOf(id) !== -1) { n += 1; id = base + "-" + n; }
    return id;
  }

  // Modules of the workbook, whether they are listed directly or grouped by day.
  function allModules() {
    var list = (state.modules || []).slice();
    (state.days || []).forEach(function (d) { list = list.concat(d.modules || []); });
    return list;
  }

  function allTaskIds() {
    var ids = [];
    allModules().forEach(function (m) {
      (m.tasks || []).forEach(function (task) { ids.push(task.id); });
    });
    return ids;
  }

  function isLockedTask(task) {
    var orig = origIds.get(task);
    return !!orig && orig === task.id && Object.prototype.hasOwnProperty.call(locked, orig);
  }

  function isLockedAnswer(task, answer) {
    var orig = origIds.get(task);
    var answers = orig ? locked[orig] : null;
    return !!answers && origIds.get(answer) === answer.id && answers.indexOf(answer.id) !== -1;
  }

  // ------------------------------------------------------------------ form fields

  function field(label, path, kind, opts) {
    opts = opts || {};
    var id = "f-" + path.replace(/\./g, "-");
    var value = getPath(path);
    var input;
    if (kind === "textarea" || kind === "lines" || kind === "rows") {
      if (kind === "lines") value = (value || []).join("\n");
      if (kind === "rows") value = (value || []).map(function (r) { return r.join(" | "); }).join("\n");
      input = el("textarea", { id: id, rows: opts.rows || 3, className: opts.mono ? "mono-input" : null });
      input.value = value || "";
    } else if (kind === "select") {
      input = el("select", { id: id });
      (opts.options || []).forEach(function (o) {
        var option = el("option", { value: o[0], text: o[1] });
        if (String(value === undefined ? (opts.fallback || "") : value) === o[0]) option.selected = true;
        input.appendChild(option);
      });
    } else if (kind === "checkbox") {
      input = el("input", { id: id, type: "checkbox" });
      input.checked = value === undefined ? !!opts.fallback : !!value;
    } else {
      input = el("input", { id: id, type: kind === "number" ? "number" : "text",
        className: opts.mono ? "mono-input" : null, min: kind === "number" ? "1" : null });
      input.value = value === undefined || value === null ? "" : value;
    }
    input.setAttribute("data-path", path);
    input.setAttribute("data-kind", kind);
    if (opts.rerender) input.setAttribute("data-rerender", "");
    if (opts.mirror) input.setAttribute("data-mirror-source", opts.mirror);
    if (opts.readonly) {
      input.readOnly = true;
      input.setAttribute("aria-readonly", "true");
    }
    var wrap = el("div", { className: "field" + (kind === "checkbox" ? " field-check" : "") + (opts.wide ? " field-wide" : ""), "data-field": path });
    if (kind === "checkbox") {
      wrap.appendChild(el("label", { className: "option", "for": id }, input, el("span", { text: label })));
    } else {
      wrap.appendChild(el("label", { className: "micro-label", "for": id, text: label }));
      wrap.appendChild(input);
    }
    if (opts.hint) wrap.appendChild(el("p", { className: "field-hint", text: opts.hint }));
    return wrap;
  }

  function parse(kind, input) {
    if (kind === "checkbox") return input.checked;
    if (kind === "number") return input.value === "" ? undefined : Number(input.value);
    if (kind === "lines") {
      return input.value.split("\n").map(function (s) { return s.trim(); })
        .filter(function (s) { return s; });
    }
    if (kind === "rows") {
      return input.value.split("\n").filter(function (s) { return s.trim(); }).map(function (line) {
        return line.split("|").map(function (c) { return c.trim(); });
      });
    }
    return input.value;
  }

  function button(action, path, label, opts) {
    opts = opts || {};
    return el("button", { type: "button", className: "button " + (opts.primary ? "" : "button-quiet"),
      "data-action": action, "data-path": path, "data-value": opts.value,
      "aria-label": opts.aria || null, title: opts.aria || null, text: label });
  }

  function itemTools(listPath, index, length) {
    var path = listPath + "." + index;
    return el("span", { className: "item-tools" },
      index > 0 ? button("move-up", path, "↑", { aria: t("move_up") }) : null,
      index < length - 1 ? button("move-down", path, "↓", { aria: t("move_down") }) : null,
      button("remove", path, "×", { aria: t("remove") }));
  }

  function options(values, prefix) {
    return values.map(function (v) { return [v, t(prefix + v)]; });
  }

  function levelOptions() {
    return (state._levels || []).map(function (l) { return [l.key, (l.label || l.key) + " (" + l.key + ")"]; });
  }

  // ------------------------------------------------------------------ sections

  function metaSection() {
    var p = "workbook";
    return el("section", { className: "panel editor-section" },
      el("h2", { className: "section-title", text: t("section_meta") }),
      el("div", { className: "field-grid" },
        field(t("field_id"), p + ".id", "text", { mono: true, readonly: true, hint: t("hint_workbook_id") }),
        field(t("field_version"), p + ".version", "text", { mono: true, hint: t("hint_version") }),
        field(t("field_title"), p + ".title", "text", { wide: true }),
        field(t("field_subtitle"), p + ".subtitle", "text", { wide: true }),
        field(t("field_brand"), p + ".brand", "text"),
        field(t("field_audience"), p + ".audience", "text", { hint: t("hint_audience") }),
        field(t("field_owner"), p + ".owner", "select", { hint: t("hint_owner"), options: ownerOptions() }),
        field(t("field_footer"), p + ".footer", "text"),
        field(t("field_description"), p + ".description", "textarea", { wide: true, rows: 2 }),
        field(t("field_intro"), p + ".intro", "textarea", { wide: true, rows: 8, hint: t("hint_markdown") }),
        field(t("signoff_enabled"), p + ".signoff.enabled", "checkbox", { fallback: true }),
        field(t("signoff_title"), p + ".signoff.title", "text")),
      headerFields(),
      colorsSection());
  }

  function ownerOptions() {
    return [["", t("owner_none")]].concat(staff.map(function (s) { return [s[0], s[1] + " (" + s[0] + ")"]; }));
  }

  function headerFields() {
    var list = getPath("workbook.header_fields") || [];
    return el("div", { className: "editor-sub" },
      el("h3", { className: "micro-label", text: t("section_header_fields") }),
      list.map(function (f, i) {
        var p = "workbook.header_fields." + i;
        return el("div", { className: "editor-row" },
          field(t("field_id"), p + ".id", "text", { mono: true }),
          field(t("header_label"), p + ".label", "text"),
          field(t("header_type"), p + ".type", "select", { options: options(HEADER_TYPES, "header_type_"), fallback: "short" }),
          field(t("answer_placeholder"), p + ".placeholder", "text"),
          itemTools("workbook.header_fields", i, list.length));
      }),
      button("add-header-field", "workbook.header_fields", "+ " + t("add_header_field")));
  }

  function colorsSection() {
    var p = "workbook.stylesheet";
    var details = el("details", { className: "editor-details" },
      el("summary", { text: t("section_colors") }),
      el("p", { className: "field-hint", text: t("hint_colors") }),
      el("div", { className: "field-grid color-grid" },
        COLOR_KEYS.map(function (k) {
          return field(t("color_" + k), p + "." + k, "text", { mono: true });
        }),
        LEVEL_COLORS.map(function (k) {
          return field(t("level_color_label", { color: t("color_name_" + k) }), p + ".level_palette." + k, "text", { mono: true });
        })));
    if (getPath(p)) details.open = true;
    return details;
  }

  function levelsSection() {
    var list = state._levels || [];
    return el("section", { className: "panel editor-section" },
      el("h2", { className: "section-title", text: t("section_levels") }),
      list.map(function (l, i) {
        var p = "_levels." + i;
        return el("div", { className: "editor-row" },
          field(t("level_key"), p + ".key", "text", { mono: true }),
          field(t("level_label"), p + ".label", "text"),
          field(t("level_color"), p + ".color", "select", { options: options(LEVEL_COLORS, "color_name_"), fallback: "blue" }),
          field(t("level_description"), p + ".description", "text"),
          itemTools("_levels", i, list.length));
      }),
      button("add-level", "_levels", "+ " + t("add_level")));
  }

  function moduleBlock(module, listPath, index, length, number) {
    var mp = listPath + "." + index;
    return el("div", { className: "editor-module" },
      el("div", { className: "editor-head" },
        el("span", { className: "module-code", "data-mirror": mp + ".code", text: module.code || "" }),
        el("strong", { "data-mirror": mp + ".title", text: module.title || "" }),
        itemTools(listPath, index, length)),
      el("div", { className: "field-grid" },
        field(t("module_code"), mp + ".code", "text", { mono: true, mirror: mp + ".code" }),
        field(t("field_title"), mp + ".title", "text", { mirror: mp + ".title" }),
        field(t("module_objective"), mp + ".objective", "textarea", { wide: true, rows: 2, hint: t("hint_markdown") })),
      el("ol", { className: "editor-tasks" },
        (module.tasks || []).map(function (task, ti) {
          return taskItem(task, mp + ".tasks", ti, module.tasks.length, task.number || (number + "." + (ti + 1)));
        })),
      button("add-task", mp + ".tasks", "+ " + t("add_task")));
  }

  function modulesSection() {
    if ((state.days || []).length) return daysSection();
    var list = state.modules || [];
    return el("section", { className: "editor-section" },
      el("h2", { className: "section-title", text: t("section_modules") }),
      el("div", { className: "panel editor-day" },
        list.map(function (module, mi) {
          return moduleBlock(module, "modules", mi, list.length, mi + 1);
        }),
        button("add-module", "modules", "+ " + t("add_module"), { primary: true })));
  }

  function daysSection() {
    var days = state.days || [];
    var moduleNumber = 0;
    return el("section", { className: "editor-section" },
      el("h2", { className: "section-title", text: t("section_days") }),
      el("p", { className: "field-hint", text: t("hint_dissolve_days") }),
      button("dissolve-days", "days", t("dissolve_days")),
      days.map(function (day, di) {
        var dp = "days." + di;
        return el("div", { className: "panel editor-day" },
          el("div", { className: "editor-head" },
            el("span", { className: "micro-label", text: t("day_label", { n: di + 1 }) }),
            el("strong", { "data-mirror": dp + ".title", text: day.title || "" }),
            itemTools("days", di, days.length)),
          el("div", { className: "field-grid" },
            field(t("field_id"), dp + ".id", "text", { mono: true }),
            field(t("field_title"), dp + ".title", "text", { mirror: dp + ".title" }),
            field(t("field_subtitle"), dp + ".subtitle", "text", { wide: true }),
            field(t("day_nav_label"), dp + ".nav_label", "text"),
            field(t("day_nav_tag"), dp + ".nav_tag", "text", { mono: true }),
            field(t("day_optional"), dp + ".optional", "checkbox")),
          (day.modules || []).map(function (module, mi) {
            moduleNumber += 1;
            return moduleBlock(module, dp + ".modules", mi, day.modules.length, moduleNumber);
          }),
          button("add-module", dp + ".modules", "+ " + t("add_module")));
      }),
      button("add-day", "days", "+ " + t("add_day"), { primary: true }));
  }

  function taskItem(task, listPath, index, length, number) {
    var tp = listPath + "." + index;
    var isOpen = !!openTasks[uid(task)];
    var level = (state._levels || []).filter(function (l) { return l.key === task.level; })[0];
    var item = el("li", { className: "editor-task" + (isOpen ? " is-open" : ""), "data-task-path": tp },
      el("div", { className: "editor-task-row" },
        el("span", { className: "task-number", text: number }),
        el("span", { className: "editor-task-title", "data-mirror": tp + ".title", text: task.title || t("untitled") }),
        level ? el("span", { className: "level level-" + (level.color || "grey"), text: level.label || level.key }) : null,
        isLockedTask(task) ? el("span", { className: "state state-waiting", text: t("has_answers") }) : null,
        el("span", { className: "item-tools" },
          button("toggle-task", tp, isOpen ? t("close") : t("edit")),
          index > 0 ? button("move-up", tp, "↑", { aria: t("move_up") }) : null,
          index < length - 1 ? button("move-down", tp, "↓", { aria: t("move_down") }) : null,
          button("remove", tp, "×", { aria: t("remove") }))));
    if (isOpen) item.appendChild(taskEditor(task, tp));
    return item;
  }

  function taskEditor(task, tp) {
    var idLocked = isLockedTask(task);
    var useBlocks = Array.isArray(task.blocks);
    return el("div", { className: "task-editor" },
      el("div", { className: "field-grid" },
        field(t("task_title"), tp + ".title", "text", { wide: true, mirror: tp + ".title" }),
        field(t("field_id"), tp + ".id", "text", { mono: true, readonly: idLocked,
          hint: idLocked ? t("id_locked") : t("hint_id") }),
        field(t("task_number"), tp + ".number", "text", { mono: true, hint: t("hint_number") }),
        field(t("task_level"), tp + ".level", "select", { options: levelOptions(), rerender: true }),
        field(t("task_duration"), tp + ".duration", "text", { mono: true, hint: t("hint_duration") })),
      el("fieldset", { className: "field layout-choice" },
        el("legend", { className: "micro-label", text: t("task_layout") }),
        el("label", { className: "option" },
          el("input", { type: "radio", name: "layout-" + tp, "data-action": "set-layout", "data-path": tp, "data-value": "fixed", checked: !useBlocks }),
          el("span", { text: t("layout_fixed") })),
        el("label", { className: "option" },
          el("input", { type: "radio", name: "layout-" + tp, "data-action": "set-layout", "data-path": tp, "data-value": "blocks", checked: useBlocks }),
          el("span", { text: t("layout_blocks") }))),
      useBlocks ? blocksEditor(task, tp) : el("div", { className: "field-grid" },
        field(t("task_requirement"), tp + ".requirement", "textarea", { wide: true, rows: 4, hint: t("hint_markdown") }),
        field(t("task_snippet"), tp + ".snippet", "textarea", { wide: true, rows: 4, mono: true, hint: t("hint_snippet") }),
        field(t("task_steps"), tp + ".steps", "lines", { wide: true, rows: 4, hint: t("hint_lines") }),
        field(t("task_questions"), tp + ".guiding_questions", "lines", { wide: true, rows: 3, hint: t("hint_lines") })),
      el("div", { className: "field-grid" },
        field(t("task_hints"), tp + ".hints", "textarea", { wide: true, rows: 5, hint: t("hint_markdown") })),
      answersEditor(task, tp),
      el("div", { className: "field-grid" },
        field(t("task_bonus"), tp + ".bonus", "textarea", { wide: true, rows: 3, hint: t("hint_markdown") })),
      el("div", { className: "trainer editor-trainer" },
        el("span", { className: "micro-label trainer-head", text: t("trainer_heading") }),
        el("div", { className: "field-grid" },
          field(t("task_expectations"), tp + ".trainer.expectations", "lines", { wide: true, rows: 3, hint: t("hint_lines") }),
          field(t("task_notes"), tp + ".trainer.notes", "textarea", { wide: true, rows: 2 }))),
      el("div", { className: "editor-preview-bar" },
        button("preview-task", tp, t("preview")),
        button("toggle-task", tp, t("close"))),
      el("div", { className: "editor-preview", "data-preview": tp }));
  }

  function answersEditor(task, tp) {
    var list = task.answers || [];
    return el("div", { className: "editor-sub" },
      el("h3", { className: "micro-label", text: t("answers") }),
      list.map(function (a, i) {
        var ap = tp + ".answers." + i;
        var type = a.type || "text";
        var aLocked = isLockedAnswer(task, a);
        return el("div", { className: "editor-answer" },
          el("div", { className: "editor-row" },
            field(t("field_id"), ap + ".id", "text", { mono: true, readonly: aLocked, hint: aLocked ? t("id_locked") : null }),
            field(t("answer_type"), ap + ".type", "select", { options: options(ANSWER_TYPES, "answer_type_"), fallback: "text", rerender: true }),
            field(t("answer_label"), ap + ".label", "text"),
            itemTools(tp + ".answers", i, list.length)),
          el("div", { className: "editor-row" },
            type === "text" || type === "short" ? field(t("answer_placeholder"), ap + ".placeholder", type === "text" ? "textarea" : "text", { rows: 2 }) : null,
            type === "text" ? field(t("answer_height"), ap + ".height", "number") : null,
            type === "text" || type === "short" ? field(t("answer_monospace"), ap + ".monospace", "checkbox") : null,
            type === "checklist" ? field(t("answer_items"), ap + ".items", "lines", { rows: 3, hint: t("hint_lines") }) : null,
            type === "choice" ? field(t("answer_options"), ap + ".options", "lines", { rows: 3, hint: t("hint_lines") }) : null,
            type === "table" ? field(t("answer_columns"), ap + ".columns", "lines", { rows: 3, hint: t("hint_lines") }) : null,
            type === "table" ? field(t("answer_rows"), ap + ".rows", "number") : null,
            type === "choice" ? field(t("answer_multiple"), ap + ".multiple", "checkbox") : null,
            type === "choice" ? field(t("answer_correct"), ap + ".correct", "lines", { rows: 2, hint: t("hint_correct") }) : null));
      }),
      button("add-answer", tp + ".answers", "+ " + t("add_answer")));
  }

  function blocksEditor(task, tp) {
    var list = task.blocks || [];
    return el("div", { className: "editor-sub" },
      el("h3", { className: "micro-label", text: t("blocks") }),
      list.map(function (b, i) {
        var bp = tp + ".blocks." + i;
        var fields = [];
        if (b.type === "text") fields.push(field(t("block_content"), bp + ".content", "textarea", { wide: true, rows: 4, hint: t("hint_markdown") }));
        if (b.type === "table") {
          fields.push(field(t("block_caption"), bp + ".caption", "text"));
          fields.push(field(t("block_columns"), bp + ".columns", "lines", { rows: 3, hint: t("hint_lines") }));
          fields.push(field(t("block_rows"), bp + ".rows", "rows", { wide: true, rows: 4, mono: true, hint: t("hint_rows") }));
        }
        if (b.type === "snippet") {
          fields.push(field(t("block_caption"), bp + ".caption", "text"));
          fields.push(field(t("block_content"), bp + ".content", "textarea", { wide: true, rows: 4, mono: true }));
        }
        if (b.type === "steps" || b.type === "questions") {
          fields.push(field(t("block_items"), bp + ".items", "lines", { wide: true, rows: 4, hint: t("hint_lines") }));
        }
        if (b.type === "image") {
          fields.push(field(t("block_src"), bp + ".src", "text", { mono: true, hint: t("hint_src") }));
          fields.push(field(t("block_alt"), bp + ".alt", "text"));
          fields.push(field(t("block_caption"), bp + ".caption", "text"));
          fields.push(assetPicker(b, bp));
        }
        if (b.type === "note") {
          fields.push(field(t("block_variant"), bp + ".variant", "select", { options: [["info", t("variant_info")], ["warning", t("variant_warning")]], fallback: "info" }));
          fields.push(field(t("block_content"), bp + ".content", "textarea", { wide: true, rows: 3, hint: t("hint_markdown") }));
        }
        return el("div", { className: "editor-answer" },
          el("div", { className: "editor-row" },
            field(t("block_type"), bp + ".type", "select", { options: options(BLOCK_TYPES, "block_type_"), rerender: true }),
            itemTools(tp + ".blocks", i, list.length)),
          el("div", { className: "field-grid" }, fields));
      }),
      button("add-block", tp + ".blocks", "+ " + t("add_block")));
  }

  // ------------------------------------------------------------------ image assets

  function isAssetSrc(src) {
    return typeof src === "string" && /^assets\/[^\\:%]+$/.test(src) && src.split("/").indexOf("..") === -1;
  }

  function fillAssetSelect(select, current) {
    select.textContent = "";
    var list = assets || [];
    select.appendChild(el("option", { value: "", text: t(list.length ? "asset_select_none" : "asset_select_empty") }));
    list.forEach(function (a) {
      var option = el("option", { value: a.src, text: a.name + " (" + Math.max(1, Math.round(a.size / 1024)) + " KB)" });
      if (a.src === current) option.selected = true;
      select.appendChild(option);
    });
  }

  function refreshAssetSelects() {
    document.querySelectorAll("[data-asset-select]").forEach(function (select) {
      fillAssetSelect(select, getPath(select.getAttribute("data-asset-select") + ".src"));
    });
  }

  function loadAssets() {
    return api("GET", "/api/editor/" + workbookId + "/assets").then(function (res) {
      if (res.ok && Array.isArray(res.data)) {
        assets = res.data;
        refreshAssetSelects();
      }
    }, function () { /* the free-text src field still works */ });
  }

  function updateThumb(bp) {
    var img = document.querySelector('[data-thumb="' + bp + '"]');
    if (!img) return;
    var block = getPath(bp) || {};
    img.alt = block.alt || t("asset_preview");
    img.classList.remove("is-broken");
    if (isAssetSrc(block.src)) {
      img.src = "/" + block.src;
      img.hidden = false;
    } else {
      img.removeAttribute("src");
      img.hidden = true;
    }
  }

  function assetMessage(key, msgKey, params, kind) {
    if (msgKey) assetMsgs[key] = { key: msgKey, params: params, kind: kind };
    else delete assetMsgs[key];
    var box = document.querySelector('[data-asset-status="' + key + '"]');
    if (box) {
      box.textContent = msgKey ? t(msgKey, params) : "";
      box.className = "editor-asset-status" + (kind ? " is-" + kind : "");
    }
  }

  function assetPicker(block, bp) {
    var key = uid(block);
    var base = "f-" + bp.replace(/\./g, "-");
    var select = el("select", { id: base + "-asset", "data-asset-select": bp });
    fillAssetSelect(select, block.src);
    var img = el("img", { className: "editor-thumb", "data-thumb": bp, alt: block.alt || t("asset_preview") });
    img.addEventListener("error", function () { img.classList.add("is-broken"); });
    if (isAssetSrc(block.src)) img.src = "/" + block.src;
    else img.hidden = true;
    var msg = assetMsgs[key];
    return el("div", { className: "field field-wide editor-asset" },
      img,
      el("div", { className: "editor-asset-controls" },
        el("div", { className: "field" },
          el("label", { className: "micro-label", "for": base + "-asset", text: t("asset_select") }),
          select),
        el("div", { className: "field" },
          el("label", { className: "micro-label", "for": base + "-file", text: t("asset_file") }),
          el("span", { className: "editor-asset-upload" },
            el("input", { id: base + "-file", type: "file", "data-asset-file": key,
              accept: "image/png,image/jpeg,image/gif,image/webp" }),
            button("upload-asset", bp, t("asset_upload"))),
          el("p", { className: "field-hint", text: t("asset_hint") })),
        el("p", { className: "editor-asset-status" + (msg && msg.kind ? " is-" + msg.kind : ""),
          "data-asset-status": key, role: "status", "aria-live": "polite",
          text: msg ? t(msg.key, msg.params) : "" })));
  }

  function uploadAsset(bp) {
    var block = getPath(bp);
    if (!block) return;
    var key = uid(block);
    var input = document.querySelector('[data-asset-file="' + key + '"]');
    var file = input && input.files && input.files[0];
    if (!file) { assetMessage(key, "asset_no_file", null, "error"); return; }
    if (file.size > MAX_ASSET_BYTES) { assetMessage(key, "asset_too_big", null, "error"); return; }
    assetMessage(key, "asset_uploading");
    var form = new FormData();
    form.append("file", file, file.name);
    fetch("/api/editor/" + workbookId + "/assets", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-Workbook": "1" },
      body: form
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (response.ok && data.src) {
          block.src = data.src;  // the block object survives re-renders and moves
          assetMsgs[key] = { key: "asset_uploaded", params: { name: data.name || data.src }, kind: "ok" };
          setDirty(true);
          render();
          loadAssets();
        } else if (response.status === 413) {
          assetMessage(key, "asset_too_big", null, "error");
        } else if (response.status === 415) {
          assetMessage(key, "asset_wrong_type", null, "error");
        } else {
          assetMessage(key, "asset_failed", null, "error");
        }
      });
    }, function () {
      assetMessage(key, "asset_network_error", null, "error");
    });
  }

  // ------------------------------------------------------------------ render

  function render() {
    var scroll = window.scrollY;
    var form = document.querySelector("[data-editor-form]");
    form.textContent = "";
    form.appendChild(metaSection());
    form.appendChild(levelsSection());
    form.appendChild(modulesSection());
    window.scrollTo(0, scroll);
  }

  // ------------------------------------------------------------------ actions

  function listAndIndex(path) {
    var parts = path.split(".");
    var index = Number(parts.pop());
    return { list: getPath(parts.join(".")), index: index, listPath: parts.join(".") };
  }

  var actions = {
    "add-day": function () {
      state.days = state.days || [];
      var ids = state.days.map(function (d) { return d.id; });
      state.days.push({ id: uniqueId("day-" + (state.days.length + 1), ids), title: t("new_day_title"), modules: [] });
    },
    "dissolve-days": function () {
      state.modules = allModules();
      delete state.days;
      openTasks = {};
    },
    "add-module": function (path) {
      var list = getPath(path) || [];
      setPath(path, list);
      var codes = [];
      allModules().forEach(function (m) { codes.push(m.code); });
      list.push({ code: uniqueId("MOD-" + String(codes.length + 1).padStart(2, "0"), codes), title: t("new_module_title"), tasks: [] });
    },
    "add-task": function (path) {
      var list = getPath(path) || [];
      setPath(path, list);
      var module = getPath(path.replace(/\.tasks$/, ""));
      var base = slug(module.code).replace(/-/g, "") || "task";
      var task = { id: uniqueId(base + "-" + (list.length + 1), allTaskIds()), title: t("new_task_title"),
        level: (state._levels[0] || {}).key, duration: "30m", answers: [{ id: "answer", label: "" }] };
      list.push(task);
      openTasks[uid(task)] = true;
    },
    "add-answer": function (path) {
      var list = getPath(path) || [];
      setPath(path, list);
      list.push({ id: uniqueId("answer-" + (list.length + 1), list.map(function (a) { return a.id; })), type: "text" });
    },
    "add-block": function (path) {
      var list = getPath(path) || [];
      setPath(path, list);
      list.push({ type: "text", content: "" });
    },
    "add-header-field": function (path) {
      var list = getPath(path) || [];
      setPath(path, list);
      list.push({ id: uniqueId("field-" + (list.length + 1), list.map(function (f) { return f.id; })), label: "", type: "short" });
    },
    "add-level": function () {
      state._levels.push({ key: uniqueId("level-" + (state._levels.length + 1), state._levels.map(function (l) { return l.key; })), label: "", color: "grey" });
    },
    "remove": function (path) {
      var x = listAndIndex(path);
      x.list.splice(x.index, 1);
    },
    "move-up": function (path) {
      var x = listAndIndex(path);
      var item = x.list.splice(x.index, 1)[0];
      x.list.splice(x.index - 1, 0, item);
    },
    "move-down": function (path) {
      var x = listAndIndex(path);
      var item = x.list.splice(x.index, 1)[0];
      x.list.splice(x.index + 1, 0, item);
    },
    "toggle-task": function (path) {
      var task = getPath(path);
      var key = uid(task);
      if (openTasks[key]) delete openTasks[key];
      else openTasks[key] = true;
      return "no-dirty";
    },
    "set-layout": function (path, value) {
      var task = getPath(path);
      if (value === "blocks" && !Array.isArray(task.blocks)) {
        var blocks = [];
        if (task.requirement) blocks.push({ type: "text", content: task.requirement });
        if (task.snippet) blocks.push({ type: "snippet", content: task.snippet });
        if (task.steps && task.steps.length) blocks.push({ type: "steps", items: task.steps });
        if (task.guiding_questions && task.guiding_questions.length) blocks.push({ type: "questions", items: task.guiding_questions });
        ["requirement", "snippet", "steps", "guiding_questions"].forEach(function (k) { delete task[k]; });
        task.blocks = blocks.length ? blocks : [{ type: "text", content: "" }];
      } else if (value === "fixed" && Array.isArray(task.blocks)) {
        task.blocks.forEach(function (b) {
          if (b.type === "text" && !task.requirement) task.requirement = b.content;
          if (b.type === "snippet" && !task.snippet) task.snippet = b.content;
          if (b.type === "steps" && !task.steps) task.steps = b.items;
          if (b.type === "questions" && !task.guiding_questions) task.guiding_questions = b.items;
        });
        delete task.blocks;
      }
    },
    "preview-task": function (path) {
      preview(path);
      return "no-render";
    },
    "upload-asset": function (path) {
      uploadAsset(path);
      return "no-render";
    }
  };

  root.addEventListener("click", function (event) {
    var target = event.target.closest("[data-action]");
    if (!target || target.type === "radio") return;
    var action = actions[target.getAttribute("data-action")];
    if (!action) return;
    event.preventDefault();
    var result = action(target.getAttribute("data-path"), target.getAttribute("data-value"));
    if (result === "no-render") return;
    if (result !== "no-dirty") setDirty(true);
    render();
  });

  root.addEventListener("change", function (event) {
    var target = event.target;
    if (target.type === "radio" && target.getAttribute("data-action") === "set-layout") {
      actions["set-layout"](target.getAttribute("data-path"), target.getAttribute("data-value"));
      setDirty(true);
      render();
      return;
    }
    if (target.hasAttribute && target.hasAttribute("data-asset-select")) {
      if (target.value) {
        setPath(target.getAttribute("data-asset-select") + ".src", target.value);
        setDirty(true);
        render();
      }
      return;
    }
    update(target, true);
  });
  root.addEventListener("input", function (event) { update(event.target, false); });

  function update(input, isChange) {
    var path = input.getAttribute && input.getAttribute("data-path");
    // Action controls (the layout radios) carry data-path too; they are not fields.
    if (!path || input.readOnly || input.getAttribute("data-action")) return;
    var kind = input.getAttribute("data-kind");
    var value = parse(kind, input);
    setPath(path, value);
    setDirty(true);
    var mirror = input.getAttribute("data-mirror-source");
    if (mirror) {
      document.querySelectorAll('[data-mirror="' + mirror + '"]').forEach(function (n) {
        n.textContent = value || "";
      });
    }
    var holder = input.closest("[data-field]");
    if (holder && holder.classList.contains("is-invalid")) {
      holder.classList.remove("is-invalid");
      var msg = holder.querySelector(".field-error");
      if (msg) msg.remove();
    }
    if (/\.blocks\.\d+\.(src|alt)$/.test(path)) updateThumb(path.replace(/\.(src|alt)$/, ""));
    if (isChange && input.hasAttribute("data-rerender")) render();
  }

  // ------------------------------------------------------------------ preview

  var lastTask = null;  // task object last worked on; the top bar previews it

  function taskPaths() {
    var paths = [];
    (state.modules || []).forEach(function (m, mi) {
      (m.tasks || []).forEach(function (task, ti) { paths.push("modules." + mi + ".tasks." + ti); });
    });
    (state.days || []).forEach(function (d, di) {
      (d.modules || []).forEach(function (m, mi) {
        (m.tasks || []).forEach(function (task, ti) { paths.push("days." + di + ".modules." + mi + ".tasks." + ti); });
      });
    });
    return paths;
  }

  function remember(target) {
    var item = target.closest && target.closest("[data-task-path]");
    if (item && state) lastTask = getPath(item.getAttribute("data-task-path"));
  }

  function previewFromBar() {
    var paths = taskPaths();
    var path = paths.filter(function (p) { return getPath(p) === lastTask; })[0] || paths[0];
    if (!path) return;
    var dialog = document.querySelector("[data-preview-dialog]");
    if (dialog.showModal) dialog.showModal();
    else dialog.setAttribute("open", "");
    preview(path, document.querySelector('[data-preview="_dialog"]'));
  }

  root.addEventListener("focusin", function (event) { remember(event.target); });
  root.addEventListener("click", function (event) { remember(event.target); });

  function preview(path, target) {
    var box = target || document.querySelector('[data-preview="' + path + '"]');
    if (!box) return;
    box.textContent = t("loading");
    api("POST", "/api/editor/preview", { task: strip(getPath(path)), levels: levelsDict() }).then(function (res) {
      if (res.ok) {
        box.innerHTML = res.data.html;  // server-rendered, escaped catalog content
        box.insertBefore(el("p", { className: "micro-label", text: t("preview_heading") }), box.firstChild);
      } else if (res.data.errors) {
        box.textContent = "";
        box.appendChild(errorList(res.data.errors.map(function (e) {
          return { path: path + "." + e.path, message: e.message };
        })));
      } else {
        box.textContent = t("load_failed");
      }
    }, function () { box.textContent = t("load_failed"); });
  }

  // ------------------------------------------------------------------ save

  function strip(value) {
    if (Array.isArray(value)) return value.map(strip);
    if (value && typeof value === "object") {
      var out = {};
      Object.keys(value).forEach(function (k) {
        if (k.charAt(0) !== "_") out[k] = strip(value[k]);
      });
      return out;
    }
    return value;
  }

  function levelsDict() {
    var levels = {};
    (state._levels || []).forEach(function (l) {
      var copy = strip(l);
      var key = copy.key;
      delete copy.key;
      levels[key] = copy;
    });
    return levels;
  }

  function payload() {
    var data = strip(state);
    data.levels = levelsDict();
    return data;
  }

  function clientPath(path) {
    var parts = path.split(".");
    if (parts[0] === "levels" && parts.length > 1) {
      var index = (state._levels || []).map(function (l) { return l.key; }).indexOf(parts[1]);
      if (index !== -1) return ["_levels", index].concat(parts.slice(2)).join(".");
      return "_levels";
    }
    return path;
  }

  function errorList(errors) {
    return el("div", { className: "form-error", role: "alert" },
      el("strong", { text: t("errors_heading") }),
      el("ul", null, errors.map(function (e) {
        var text = (e.path ? e.path + ": " : "") + e.message;
        return el("li", null, el("a", { href: "#", "data-goto": clientPath(e.path), text: text }));
      })));
  }

  function showErrors(errors) {
    // Open every task that contains an error, then mark the fields.
    errors.forEach(function (e) {
      var m = clientPath(e.path).match(/^((?:days\.\d+\.)?modules\.\d+\.tasks\.\d+)/);
      if (m) {
        var task = getPath(m[1]);
        if (task) openTasks[uid(task)] = true;
      }
    });
    render();
    var box = document.querySelector("[data-editor-messages]");
    box.textContent = "";
    box.appendChild(errorList(errors));
    errors.forEach(function (e) {
      var target = findField(clientPath(e.path));
      if (!target) return;
      target.classList.add("is-invalid");
      target.appendChild(el("p", { className: "field-error", text: e.message }));
    });
    box.scrollIntoView({ block: "start" });
  }

  function findField(path) {
    var parts = path.split(".");
    while (parts.length) {
      var node = document.querySelector('[data-field="' + parts.join(".") + '"]');
      if (node) return node;
      parts.pop();
    }
    return null;
  }

  function save(confirmDelete) {
    if (busy) return;
    busy = true;
    status("saving");
    var messages = document.querySelector("[data-editor-messages]");
    messages.textContent = "";
    api("POST", "/api/editor/" + workbookId, {
      data: payload(), base_hash: baseHash, confirm_delete: confirmDelete || {}
    }).then(function (res) {
      busy = false;
      if (res.ok) {
        baseHash = res.data.base_hash;
        rememberOrigIds();
        dirty = false;
        status("saved", { version: res.data.version }, "ok");
        render();
      } else if (res.status === 422 && res.data.errors) {
        status("has_errors", null, "error");
        showErrors(res.data.errors);
      } else if (res.status === 409 && res.data.confirm) {
        status("unsaved");
        showConfirm(res.data.confirm);
      } else if (res.status === 409) {
        status("conflict_short", null, "error");
        messages.appendChild(el("div", { className: "form-error", role: "alert" },
          el("p", { text: t("conflict") }),
          el("button", { type: "button", className: "button", "data-reload": "", text: t("reload") })));
      } else {
        status("save_failed", null, "error");
      }
    }, function () {
      busy = false;
      status("save_failed", null, "error");
    });
  }

  function showConfirm(confirm) {
    var box = document.querySelector("[data-editor-messages]");
    box.textContent = "";
    var items = Object.keys(confirm).map(function (taskId) {
      var answers = confirm[taskId];
      return el("li", { text: answers.length ? t("confirm_answers", { id: taskId, answers: answers.join(", ") }) : t("confirm_task", { id: taskId }) });
    });
    var panel = el("div", { className: "confirm-box", role: "alertdialog", "aria-labelledby": "confirm-title" },
      el("p", { id: "confirm-title" }, el("strong", { text: t("confirm_heading") })),
      el("ul", null, items),
      el("p", { text: t("confirm_text") }),
      el("div", { className: "editor-preview-bar" },
        el("button", { type: "button", className: "button", "data-confirm-save": "", text: t("confirm_yes") }),
        el("button", { type: "button", className: "button button-quiet", "data-confirm-cancel": "", text: t("confirm_no") })));
    box.appendChild(panel);
    panel.querySelector("[data-confirm-save]").addEventListener("click", function () {
      box.textContent = "";
      save(confirm);
    });
    panel.querySelector("[data-confirm-cancel]").addEventListener("click", function () {
      box.textContent = "";
    });
    panel.querySelector("[data-confirm-save]").focus();
  }

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-editor-preview]")) { previewFromBar(); return; }
    var save_ = event.target.closest("[data-editor-save]");
    if (save_) { event.preventDefault(); save(); return; }
    if (event.target.closest("[data-reload]")) { dirty = false; window.location.reload(); return; }
    var go = event.target.closest("[data-goto]");
    if (go) {
      event.preventDefault();
      var target = findField(go.getAttribute("data-goto"));
      if (target) {
        target.scrollIntoView({ block: "center" });
        var input = target.querySelector("input, textarea, select");
        if (input) input.focus();
      }
    }
  });

  window.addEventListener("beforeunload", function (event) {
    if (dirty) {
      event.preventDefault();
      event.returnValue = t("unsaved_leave");
      return event.returnValue;
    }
  });

  // ------------------------------------------------------------------ load

  function rememberOrigIds() {
    allModules().forEach(function (m) {
      (m.tasks || []).forEach(function (task) {
        origIds.set(task, task.id);
        (task.answers || []).forEach(function (a) { origIds.set(a, a.id); });
      });
    });
  }

  Promise.all([api("GET", "/api/editor/strings"), api("GET", "/api/editor/" + workbookId)]).then(function (results) {
    if (!results[0].ok || !results[1].ok) throw new Error("load");
    T = results[0].data;
    var loaded = results[1].data;
    state = loaded.data;
    baseHash = loaded.base_hash;
    locked = loaded.locked || {};
    state._levels = Object.keys(state.levels || {}).map(function (key) {
      var level = state.levels[key] || {};
      var copy = { key: key };
      Object.keys(level).forEach(function (k) { copy[k] = level[k]; });
      return copy;
    });
    delete state.levels;
    rememberOrigIds();
    staff = loaded.staff || [];
    document.querySelectorAll("[data-editor-preview]").forEach(function (b) { b.disabled = false; });
    document.querySelectorAll("[data-editor-save]").forEach(function (b) { b.disabled = false; });
    status(null);
    render();
    loadAssets();
  }).catch(function () {
    var box = document.querySelector("[data-editor-messages]");
    box.textContent = root.getAttribute("data-text-failed") || "";
  });
})();

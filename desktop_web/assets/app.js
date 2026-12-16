"use strict";

const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const editors = new Map();
let api;
let current;
let pollTimer;
let toastTimer;
let picking = false;
let starting = false;
let exporting = false;
let commands = Promise.resolve();

function toast(message) {
  $("#toast").textContent = message;
  $("#toast").classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("#toast").classList.remove("on"), 3000);
}

function buildFields(sections) {
  sections.forEach(({title, fields}, index) => {
    const group = document.createElement("div");
    group.className = "field-group";
    group.innerHTML = '<div class="sec-head"><span class="sec-t"></span></div>';
    group.querySelector(".sec-t").textContent = title;
    for (const {key, label} of fields) {
      const row = document.createElement("div");
      row.className = "frow";
      row.innerHTML = '<span class="flabel"></span><span class="fval" role="textbox" spellcheck="false"></span><span class="fstate"><span></span><small></small></span>';
      const name = row.querySelector(".flabel");
      name.textContent = name.title = label;
      const input = row.querySelector(".fval");
      input.setAttribute("aria-label", label);
      const editor = {input, status: row.querySelector(".fstate"), draft: null, pending: null};
      editors.set(key, editor);
      input.addEventListener("input", () => {
        editor.draft = {generation: current.generation, value: input.textContent};
      });
      input.addEventListener("blur", () => {
        const draft = editor.draft;
        if (!draft) return;
        editor.draft = null;
        editor.pending = draft;
        send(() => api.edit_field(draft.generation, key, draft.value), snapshot => {
          if (editor.pending === draft) editor.pending = null;
          applySnapshot(snapshot);
        }, () => {
          if (editor.pending === draft) editor.pending = null;
          if (current) applySnapshot(current);
        });
      });
      input.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          input.blur();
        }
      });
      group.append(row);
    }
    $(index < 2 ? "#cardA" : "#cardB").append(group);
  });
}

function applySnapshot(state) {
  if (!state || (current && state.revision < current.revision)) return;
  const reset = !current || state.generation !== current.generation;
  current = state;
  if (editors.size === 0) buildFields(state.sections);
  const running = state.task.state === "running";
  const choosing = state.task.state === "choose_page";
  for (const section of state.sections) {
    for (const field of section.fields) {
      const editor = editors.get(field.key);
      if (reset) {
        editor.draft = editor.pending = null;
        if (document.activeElement === editor.input) editor.input.blur();
      }
      if (!editor.draft && !editor.pending && document.activeElement !== editor.input) {
        editor.input.textContent = field.value;
      }
      editor.input.contentEditable = running || choosing ? "false" : "plaintext-only";
      editor.status.firstElementChild.textContent = field.status;
      editor.status.lastElementChild.textContent = field.format;
      editor.status.title = [field.status, field.format].filter(Boolean).join(" · ");
      editor.status.classList.toggle("warn", /待核对|需补充|未通过/.test(editor.status.title));
    }
  }
  const aiOcr = state.ai_ocr || {enabled: false, configured: false, model: ""};
  $("#aiToggle").checked = aiOcr.enabled;
  $("#aiToggle").disabled = running || choosing;
  $("#btnAiConfig").disabled = running || choosing;
  $("#btnAiConfig").classList.toggle("needs-config", aiOcr.enabled && !aiOcr.configured);
  $("#btnAiConfig").title = aiOcr.configured
    ? `当前模型：${aiOcr.model}`
    : "点击配置云端 AI 识图接口";
  $("#extractLabel").textContent = aiOcr.enabled ? "AI 提取" : "开始提取";

  $("#srcName").textContent = state.file?.name ?? "尚未选择文件";
  $("#srcName").title = state.file?.name ?? "";
  $("#srcMeta").textContent = state.file
    ? state.file.type + " · " + state.file.bytes.toLocaleString("zh-CN") + " 字节"
    : "支持 PDF、PNG、JPG、JPEG";
  $("#tplName").textContent = state.templates[state.template];
  const businessType = $("#businessType");
  if (businessType.disabled) {
    businessType.replaceChildren(...state.business_types.map(label => new Option(label, label)));
    businessType.disabled = false;
  }
  businessType.value = state.business_type;
  $("#signatureOption").hidden = state.template !== "person";
  const signatureSwitch = $("#fillSignatureNames");
  signatureSwitch.checked = state.fill_signature_names;
  signatureSwitch.disabled = false;
  $("#outFile").textContent = state.export_name ? "已保存：" + state.export_name : "";
  $("#outFile").title = state.export_name || "";
  $("#btnGen").disabled = exporting || running || choosing;
  $$(".seg button").forEach(button => {
    const active = button.dataset.mode === state.template;
    button.classList.toggle("on", active);
    button.setAttribute("aria-selected", String(active));
  });
  $("#btnPick").disabled = picking;
  $("#btnExtract").disabled = starting || !state.file || running || choosing;
  $("#sbDot").classList.toggle("busy", running);
  $("#ribbon").classList.toggle("on", running);
  $("#sbTxt").textContent = state.task.message;
  $("#sbMid").textContent = state.task.elapsed === null ? "" : "耗时 " + state.task.elapsed.toFixed(2) + " 秒";
  $("#timingButton").disabled = !state.task.timings;
  renderSeals(state.seals);
  const dialog = $("#pageDialog");
  if (choosing) {
    $("#pageRange").textContent = state.task.message + "（1–" + state.task.page_count + "）";
    $("#pageNumber").max = state.task.page_count;
    if (!dialog.open) {
      $("#pageNumber").value = "";
      dialog.showModal();
    }
  } else if (dialog.open) {
    dialog.close();
  }
  clearTimeout(pollTimer);
  if (running || state.seals.busy) pollTimer = setTimeout(poll, 250);
}

async function poll() {
  try {
    applySnapshot(await api.snapshot());
  } catch {
    $("#sbTxt").textContent = "无法读取提取状态，正在重试连接";
    pollTimer = setTimeout(poll, 1000);
  }
}

// 按输入顺序提交编辑，避免旧草稿晚到覆盖新值。
function send(operation, onSuccess = applySnapshot, onError = () => {}) {
  const next = commands.then(operation).then(onSuccess, () => {
    onError();
    toast("桌面桥接调用失败，请重试。");
  });
  commands = next.catch(() => {});
  return next;
}

/* ---------------- AI 识图开关与 API 配置弹窗 ---------------- */
const aiConfigDialog = $("#aiConfigDialog");

$("#aiToggle").addEventListener("change", event => {
  const enabled = event.target.checked;
  send(() => api.set_ai_ocr_enabled(enabled), state => {
    applySnapshot(state);
    if (enabled && !state.ai_ocr?.configured) {
      toast("已开启 AI 识图，请先点击「API 配置」填写接口信息");
    }
  }, () => {
    event.target.checked = Boolean(current?.ai_ocr?.enabled);
  });
});

$("#btnAiConfig").addEventListener("click", async () => {
  if (!api) return;
  $("#aiTestStatus").textContent = "";
  $("#aiTestStatus").className = "ai-test-status";
  try {
    const cfg = await api.get_ai_config();
    $("#aiBaseUrl").value = cfg.base_url || "";
    $("#aiApiKey").value = cfg.api_key || "";
    $("#aiModel").value = cfg.model || "";
    aiConfigDialog.showModal();
  } catch {
    toast("读取 API 配置失败");
  }
});

$("#btnAiCancel").addEventListener("click", () => aiConfigDialog.close());

$("#btnAiClear").addEventListener("click", () => {
  $("#aiBaseUrl").value = "";
  $("#aiApiKey").value = "";
  $("#aiModel").value = "";
  $("#aiTestStatus").textContent = "已清空输入框，点击「保存配置」生效";
  $("#aiTestStatus").className = "ai-test-status";
});

$("#btnAiTest").addEventListener("click", async () => {
  if (!api) return;
  const baseUrl = $("#aiBaseUrl").value.trim();
  const apiKey = $("#aiApiKey").value.trim();
  const model = $("#aiModel").value.trim();
  const statusEl = $("#aiTestStatus");
  const testBtn = $("#btnAiTest");
  statusEl.textContent = "正在测试连接…";
  statusEl.className = "ai-test-status";
  testBtn.disabled = true;
  try {
    const res = await api.test_ai_config(baseUrl, apiKey, model);
    statusEl.textContent = res.message || (res.ok ? "连接成功" : "连接失败");
    statusEl.className = "ai-test-status " + (res.ok ? "ok" : "err");
  } catch {
    statusEl.textContent = "测试请求异常，请重试";
    statusEl.className = "ai-test-status err";
  } finally {
    testBtn.disabled = false;
  }
});

$("#aiConfigForm").addEventListener("submit", event => {
  event.preventDefault();
  const baseUrl = $("#aiBaseUrl").value.trim();
  const apiKey = $("#aiApiKey").value.trim();
  const model = $("#aiModel").value.trim();
  send(() => api.save_ai_config(baseUrl, apiKey, model), result => {
    if (result.snapshot) applySnapshot(result.snapshot);
    aiConfigDialog.close();
    toast("AI 识图配置已保存到本机");
  });
});

/* ---------------- 原有文件、提取、印章与导出逻辑 ---------------- */
$("#btnPick").addEventListener("click", async () => {
  if (!api || picking) return;
  picking = true;
  $("#btnPick").disabled = true;
  try {
    const result = await api.choose_file();
    if (result.status === "selected") applySnapshot(result.snapshot);
    if (result.status === "error") toast(result.message);
  } catch {
    toast("文件选择器调用失败。");
  } finally {
    picking = false;
    $("#btnPick").disabled = false;
  }
});

$("#btnExtract").addEventListener("click", () => {
  if (!api || starting) return;
  starting = true;
  $("#btnExtract").disabled = true;
  const generation = current.generation;
  send(() => api.start_extraction(generation), state => {
    starting = false;
    applySnapshot(state);
  }, () => {
    starting = false;
    applySnapshot(current);
  });
});

$("#pageForm").addEventListener("submit", event => {
  event.preventDefault();
  const generation = current.generation;
  const page = $("#pageNumber").valueAsNumber;
  send(() => api.submit_page(generation, page));
});
function cancelPage() {
  const generation = current.generation;
  send(() => api.cancel_page(generation));
}
$("#cancelPage").addEventListener("click", cancelPage);
$("#pageDialog").addEventListener("cancel", event => {
  event.preventDefault();
  cancelPage();
});
$$(".seg button").forEach(button => button.addEventListener("click", () => {
  if (api) send(() => api.set_template(button.dataset.mode));
}));
$("#businessType").addEventListener("change", event => {
  const choice = event.target.value;
  send(() => api.set_business_type(choice), applySnapshot, () => {
    event.target.value = current.business_type;
  });
});
$("#fillSignatureNames").addEventListener("change", event => {
  const enabled = event.target.checked;
  send(() => api.set_fill_signature_names(enabled), applySnapshot, () => {
    event.target.checked = current.fill_signature_names;
  });
});
$("#timingButton").addEventListener("click", () => {
  const timings = current.task.timings;
  const labels = {
    lock_wait: "OCR 锁等待", model_initialization: "模型初始化", pdf_open: "PDF 打开",
    image_loading: "图片读取与预处理", page_detection: "目标页定位",
    title_ocr: "标题 OCR（定位子阶段）", page_rendering: "目标页渲染", page_ocr: "申请表格 OCR",
    field_matching: "字段匹配", local_supplement: "局部 OCR"
  };
  const list = $("#timingList");
  list.replaceChildren();
  for (const [key, label] of Object.entries(labels)) {
    const metric = timings[key];
    if (!metric?.calls && !(key === "model_initialization" && timings.model_reused)) continue;
    const title = document.createElement("dt");
    const value = document.createElement("dd");
    title.textContent = label;
    value.textContent = key === "model_initialization" && timings.model_reused
      ? "已复用" : metric.calls + " 次 · " + metric.elapsed.toFixed(3) + " 秒";
    list.append(title, value);
  }
  $("#timingDialog").showModal();
});

async function connect() {
  if (api || !window.pywebview?.api) return;
  api = window.pywebview.api;
  try {
    applySnapshot(await api.snapshot());
  } catch {
    api = null;
    $("#sbTxt").textContent = "桌面桥接未就绪";
    setTimeout(connect, 1000);
  }
}
let renderedSealRevision;
let sealDrag = null;
let dropHighlight = null;

function clearDropHighlight() {
  if (!dropHighlight) return;
  delete dropHighlight.dataset.dropHint;
  delete dropHighlight.dataset.dropSide;
  dropHighlight = null;
}

function bindSealDrag(handle, entry, state) {
  handle.draggable = true;
  handle.addEventListener("dragstart", event => {
    if (current.seals.revision !== state.revision) {
      event.preventDefault();
      return;
    }
    sealDrag = {entry, token: state.token, revision: state.revision};
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/x-effi-seal", "move");
    const image = handle.closest(".cand, .slot").querySelector("img");
    if (image?.complete && image.naturalWidth) event.dataTransfer.setDragImage(image, 14, 14);
    document.body.classList.add("seal-dragging");
  });
}

function clearSealDrag() {
  sealDrag = null;
  clearDropHighlight();
  document.body.classList.remove("seal-dragging");
}

function sealDropTarget(event) {
  if (!sealDrag || sealDrag.revision !== current.seals.revision) return null;
  const stage = event.target.closest("#sealStage");
  if (stage) {
    // 画布标题、底部及格间空隙按鼠标到采集格边界的距离选落点。
    let slot = event.target.closest("[data-seal-slot]");
    if (!slot) {
      let nearest = Infinity;
      for (const candidate of stage.querySelectorAll("[data-seal-slot]")) {
        const rect = candidate.getBoundingClientRect();
        const distance = Math.hypot(
          Math.max(rect.left - event.clientX, 0, event.clientX - rect.right),
          Math.max(rect.top - event.clientY, 0, event.clientY - rect.bottom)
        );
        if (distance < nearest) {
          nearest = distance;
          slot = candidate;
        }
      }
    }
    if (!slot) return null;
    const target = Number(slot.dataset.sealSlot);
    const occupied = current.seals.entries.some(entry => entry.slot === target);
    const blocked = !sealDrag.entry.selectable;
    const hint = blocked ? "请先加载原图"
      : sealDrag.entry.slot === target ? "当前采集格"
      : occupied ? (sealDrag.entry.selected ? "交换位置" : "替换印章")
      : sealDrag.entry.selected ? "移动到这里" : "加入采集";
    return {element: slot, kind: "slot", target, hint, blocked};
  }
  const row = event.target.closest(".cand");
  if (!row || row.dataset.id === sealDrag.entry.id) return null;
  const rect = row.getBoundingClientRect();
  const kind = event.clientY < rect.top + rect.height / 2 ? "before" : "after";
  return {element: row, kind, target: row.dataset.id, hint: ""};
}

document.addEventListener("dragover", event => {
  if (!sealDrag) return;
  clearDropHighlight();
  const drop = sealDropTarget(event);
  if (!drop) return;
  event.preventDefault();
  // 未框选时接收放下动作以给出提示，跳过后端写入。
  event.dataTransfer.dropEffect = "move";
  dropHighlight = drop.element;
  drop.element.dataset.dropSide = drop.kind;
  if (drop.hint) drop.element.dataset.dropHint = drop.hint;
}, true);
document.addEventListener("dragend", clearSealDrag);
document.addEventListener("drop", event => {
  if (!sealDrag) return;
  event.preventDefault();
  const {entry, token, revision} = sealDrag;
  const drop = sealDropTarget(event);
  clearSealDrag();
  if (!drop) return;
  if (drop.blocked) {
    toast(entry.selection_hint || "没有可用的印章图片");
    return;
  }
  // 只渲染 Python 确认的列表，失败时用快照对齐两处显示。
  send(() => api.drop_seal(token, revision, entry.id, entry.version, drop.kind, drop.target), result => {
    applySnapshot(result.snapshot);
    if (result.error) toast(result.error);
  }, () => { void poll(); });
}, true);

let requestingSealExtraction = false;
function renderSeals(state) {
  const source = state.source + (state.filename ? "：" + state.filename : "");
  $("#stageSrc").textContent = source;
  $("#stageSrc").title = source;
  const otherActive = state.source === "其他文件";
  $("#sealCurrent").disabled = false;
  $("#sealOther").disabled = false;
  $("#sealCurrent").setAttribute("aria-pressed", String(!otherActive));
  $("#sealOther").setAttribute("aria-pressed", String(otherActive));
  $("#sealOther").title = state.saved_other
    ? (otherActive ? "重新选择文件：" : "切回上次选择的文件：") + state.saved_other
    : "选择其他印章文件";
  $("#sealChangeFile").hidden = !state.saved_other;
  $("#sealExtract").disabled = requestingSealExtraction || state.busy || !state.filename;
  $("#sealExtract span").textContent = state.busy ? "提取中…" : state.extracted ? "重新提取" : "提取印章";
  $("#sealPage").hidden = !state.pages;
  $("#sealPage").disabled = state.busy;
  $("#sealStatus").textContent = $("#sealStatus").title = state.filename
    ? state.message : "请先导入申请表 PDF，或选择其他文件";
  if (renderedSealRevision === state.revision) return;
  clearSealDrag();
  renderedSealRevision = state.revision;
  const list = $("#candList");
  const scroll = list.scrollTop;
  list.replaceChildren();
  if (!state.entries.length) {
    const empty = document.createElement("div");
    empty.className = "cands-empty";
    empty.textContent = "暂无候选";
    list.append(empty);
  }
  for (const [index, entry] of state.entries.entries()) {
    const row = document.createElement("div");
    row.className = entry.selected ? "cand sel" : "cand";
    row.dataset.id = entry.id;
    row.innerHTML = '<input type="checkbox" class="seal-check"><button type="button" class="seal-thumb"><img class="cthumb" alt=""><span class="seal-thumb-overlay" aria-hidden="true"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="5.5"></circle><path d="m15 15 5 5"></path></svg></span></button><div class="cmeta"><b></b><span></span></div>';
    const check = row.querySelector("input");
    check.checked = entry.selected;
    check.disabled = !entry.selectable;
    check.title = entry.selection_hint;
    check.setAttribute("aria-label", "勾选 " + entry.source + " · " + entry.context);
    check.onclick = event => {
      event.preventDefault();
      send(() => api.toggle_seal(state.token, entry.id, entry.version));
    };
    const thumbnail = row.querySelector(".seal-thumb");
    const image = thumbnail.querySelector("img");
    image.draggable = false;
    const unavailable = "原图不可用，请重新提取印章";
    thumbnail.disabled = !entry.can_preview;
    if (entry.thumbnail) image.src = entry.thumbnail;
    thumbnail.title = entry.can_preview ? (entry.selectable ? "放大预览" : "加载高清原图") : unavailable;
    thumbnail.setAttribute("aria-label", thumbnail.title + " · " + entry.source);
    thumbnail.onclick = () => openSeal(entry, !entry.selectable);
    row.querySelector("b").textContent = entry.source;
    row.querySelector(".cmeta span").textContent = entry.page && entry.selection_hint
      ? `${entry.context} · ${entry.selectable ? "建议先框选" : "仅有缩略图"}` : entry.context;
    row.title = [entry.source, entry.context, entry.selection_hint].filter(Boolean).join(" · ");
    const grip = document.createElement("span");
    grip.className = "seal-grip";
    grip.textContent = "⠿";
    grip.title = "拖动调整候选顺序或放入采集格";
    grip.setAttribute("aria-hidden", "true");
    bindSealDrag(grip, entry, state);
    row.prepend(grip);
    const actions = document.createElement("div");
    actions.className = "cacts";
    for (const [step, label] of [[-1, "上移"], [1, "下移"]]) {
      const button = document.createElement("button");
      button.className = "icon-btn";
      button.textContent = step < 0 ? "↑" : "↓";
      button.title = label;
      button.setAttribute("aria-label", label + " " + entry.source);
      button.disabled = index + step < 0 || index + step >= state.entries.length;
      button.onclick = () => send(() => api.move_seal(state.token, entry.id, entry.version, step));
      actions.append(button);
    }
    row.append(actions);
    list.append(row);
  }
  list.scrollTop = scroll;
  $("#stageCount").textContent = "候选 " + state.entries.length + " 张";
  const selected = state.entries.filter(entry => entry.selected);
  $("#candCount").textContent = selected.length + " / 3";
  $("#heroNum").textContent = selected.length;
  $("#slots").replaceChildren(...Array.from({length: 3}, (_, index) => {
    const entry = selected.find(candidate => candidate.slot === index);
    const slot = document.createElement("div");
    slot.className = entry ? "slot filled" : "slot";
    slot.dataset.sealSlot = index;
    slot.innerHTML = '<span class="slot-no"></span>';
    slot.firstElementChild.textContent = "0" + (index + 1);
    if (entry) {
      const paper = document.createElement("div");
      paper.className = "paper";
      const image = document.createElement("img");
      image.src = entry.thumbnail;
      image.alt = entry.context;
      image.draggable = false;
      paper.append(image);
      slot.append(paper);
      paper.title = "拖动调整采集格顺序";
      bindSealDrag(paper, entry, state);
    } else {
      const mark = document.createElement("span");
      mark.textContent = "—";
      slot.append(mark);
    }
    return slot;
  }));
}

$("#sealCurrent").addEventListener("click", () => send(() => api.use_current_pdf()));
$("#btnGen").addEventListener("click", () => {
  if (exporting || !current) return;
  exporting = true;
  $("#btnGen").disabled = true;
  const generation = current.generation;
  // 先等待失焦时提交的字段编辑，再捕获导出快照。
  send(() => api.export_word(generation), result => {
    exporting = false;
    applySnapshot(result.snapshot || current);
    if (result.status === "saved") toast("Word 文件已保存");
    if (result.status === "error") toast(result.message);
  }, () => {
    exporting = false;
    applySnapshot(current);
  });
});
$("#sealExtract").addEventListener("click", () => {
  if (requestingSealExtraction || current.seals.busy || !current.seals.filename) return;
  requestingSealExtraction = true;
  $("#sealExtract").disabled = true;
  send(() => api.extract_seals(), state => {
    requestingSealExtraction = false;
    applySnapshot(state);
  }, () => {
    requestingSealExtraction = false;
    renderSeals(current.seals);
  });
});

function chooseSealFile() {
  return send(() => api.choose_seal_file(), result => {
    if (result.status === "selected") applySnapshot(result.snapshot);
    if (result.status === "error") toast(result.message);
  });
}

$("#sealOther").addEventListener("click", () => {
  if (current.seals.source === "当前 PDF" && current.seals.saved_other) {
    send(() => api.use_saved_seal_file());
  } else {
    chooseSealFile();
  }
});
$("#sealChangeFile").addEventListener("click", chooseSealFile);

const cropDialog = $("#cropDialog");
const cropView = $("#cropView");
const cropImage = $("#cropImage");
const cropBox = $("#cropBox");
let previewRequest = 0;
let picture = null;
let selection = null;
let gesture = null;
let spaceDown = false;
let fitMode = true;
let fitPending = false;
let cropKeys;
let backdropPointer = null;
let transform = {scale: 1, x: 0, y: 0};

function drawCrop() {
  const {scale, x, y} = transform;
  cropImage.style.left = x + "px";
  cropImage.style.top = y + "px";
  cropImage.style.width = picture.width * scale + "px";
  cropImage.style.height = picture.height * scale + "px";
  cropBox.hidden = !selection;
  if (selection) {
    const [left, top, right, bottom] = selection;
    cropBox.style.left = x + left * scale + "px";
    cropBox.style.top = y + top * scale + "px";
    cropBox.style.width = (right - left) * scale + "px";
    cropBox.style.height = (bottom - top) * scale + "px";
  }
}

function fitScale() {
  const padding = picture.canCrop ? 0 : 24;
  const ratio = Math.min((cropView.clientWidth - padding) / picture.width,
                         (cropView.clientHeight - padding) / picture.height);
  return picture.canCrop ? 0.88 * ratio : ratio;
}

function sizePreview() {
  if (!picture || picture.canCrop || !cropDialog.open) return;
  // 预览按图像比例收紧画布，工具按钮所需宽度留给弹窗本身。
  const widthLimit = Math.min(820, Math.max(76, window.innerWidth * 0.95 - 70));
  const heightLimit = Math.min(480, Math.max(60, window.innerHeight * 0.60 - 24));
  const scale = Math.min(5, widthLimit / picture.width, heightLimit / picture.height);
  const width = Math.ceil(picture.width * scale) + 24;
  const height = Math.ceil(picture.height * scale) + 24;
  cropDialog.style.width = Math.max(388, width + 42) + "px";
  cropView.style.width = width + "px";
  cropView.style.height = Math.max(54, height) + "px";
}

function fitCrop(actual = false) {
  if (!picture || !cropView.clientWidth || !cropView.clientHeight) return;
  fitMode = !actual;
  const scale = actual ? 1 : fitScale();
  transform = {scale, x: (cropView.clientWidth - picture.width * scale) / 2,
               y: (cropView.clientHeight - picture.height * scale) / 2};
  drawCrop();
}

// 自动适配随画布变化，拖动中延后更新以保持坐标映射稳定。
new ResizeObserver(() => {
  if (!cropDialog.open || !picture || !fitMode) return;
  if (gesture) fitPending = true;
  else fitCrop();
}).observe(cropView);

async function openSeal(entry, original, page = null) {
  const request = ++previewRequest;
  const token = current.seals.token;
  cropDialog.classList.toggle("compact-preview", !original);
  cropDialog.style.removeProperty("width");
  cropView.style.removeProperty("width");
  cropView.style.removeProperty("height");
  picture = selection = gesture = null;
  fitMode = true;
  fitPending = false;
  spaceDown = false;
  cropImage.onload = cropImage.onerror = null;
  cropImage.removeAttribute("src");
  cropBox.hidden = true;
  $("#cropReopen").hidden = true;
  $("#cropSave").disabled = $("#cropCopy").disabled = true;
  $("#cropTitle").textContent = original ? "框选印章" : "预览印章";
  $("#cropStatus").textContent = "正在读取图片…";
  if (!cropDialog.open) {
    cropDialog.showModal();
    bindCropKeys();
  }
  const active = () => request === previewRequest && cropDialog.open;
  try {
    const result = await api.preview_seal(token, entry?.id ?? null, entry?.version ?? null, original, page);
    if (!active()) return;
    if (result.status !== "ready" || token !== current.seals.token) {
      $("#cropStatus").textContent = result.message || "来源已变更，请重新打开";
      return;
    }
    cropImage.onload = () => {
      if (!active()) return;
      picture = {...result, canCrop: original};
      sizePreview();
      fitCrop();
      $("#cropReopen").hidden = original;
      $("#cropStatus").textContent = original
        ? "拖动框选 · 滚轮缩放 · 空格或中键平移 · 可关闭后直接选用原图" : result.context;
    };
    cropImage.onerror = () => {
      if (active()) $("#cropStatus").textContent = "无法显示图片，请重新提取印章";
    };
    cropImage.src = result.url;
    const snapshot = await api.snapshot();
    if (active()) applySnapshot(snapshot);
  } catch {
    if (active()) $("#cropStatus").textContent = "读取图片失败，请重试";
  }
}

function viewPoint(event) {
  const rect = cropView.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

function imagePoint([x, y]) {
  return [Math.max(0, Math.min(picture.width, (x - transform.x) / transform.scale)),
          Math.max(0, Math.min(picture.height, (y - transform.y) / transform.scale))];
}

cropView.addEventListener("wheel", event => {
  if (!picture || gesture) return;
  event.preventDefault();
  const [x, y] = viewPoint(event);
  fitMode = false;
  const fitted = fitScale();
  const scale = Math.min(Math.max(8, fitted * 4), Math.max(Math.min(0.03, fitted), transform.scale * Math.exp(-event.deltaY * 0.002)));
  const ratio = scale / transform.scale;
  transform = {scale, x: x - (x - transform.x) * ratio, y: y - (y - transform.y) * ratio};
  drawCrop();
}, {passive: false});

cropView.addEventListener("pointerdown", event => {
  if (!picture || gesture || $("#cropCancel").disabled || ![0, 1].includes(event.button)) return;
  const pan = spaceDown || event.button === 1 || !picture.canCrop;
  if (pan) fitMode = false;
  const point = viewPoint(event);
  gesture = {pan, point, anchor: imagePoint(point), id: event.pointerId};
  cropView.focus({preventScroll: true});
  if (!pan) {
    selection = null;
    cropBox.hidden = true;
    $("#cropSave").disabled = $("#cropCopy").disabled = true;
  }
  cropView.setPointerCapture(event.pointerId);
  event.preventDefault();
});
function updateGesture(event) {
  if (!gesture || event.pointerId !== gesture.id) return;
  const point = viewPoint(event);
  if (gesture.pan) {
    transform.x += point[0] - gesture.point[0];
    transform.y += point[1] - gesture.point[1];
    gesture.point = point;
  } else {
    const [x, y] = imagePoint(point);
    const [a, b] = gesture.anchor;
    selection = [Math.floor(Math.min(a, x)), Math.floor(Math.min(b, y)),
                 Math.ceil(Math.max(a, x)), Math.ceil(Math.max(b, y))];
  }
  drawCrop();
}
cropView.addEventListener("pointermove", updateGesture);
cropView.addEventListener("pointerup", event => {
  if (!gesture || gesture.id !== event.pointerId) return;
  updateGesture(event);
  endGesture(event);
  const valid = selection && selection[2] > selection[0] && selection[3] > selection[1];
  $("#cropSave").disabled = $("#cropCopy").disabled = !valid;
});
function endGesture(event) {
  if (gesture?.id !== event.pointerId) return;
  gesture = null;
  if (fitPending) {
    fitPending = false;
    if (fitMode) fitCrop();
  }
}
cropView.addEventListener("lostpointercapture", endGesture);
cropView.addEventListener("pointercancel", endGesture);

function bindCropKeys() {
  cropKeys?.abort();
  cropKeys = new AbortController();
  const options = {signal: cropKeys.signal};
  cropDialog.addEventListener("keydown", event => {
    if (event.code === "Space" && !event.target.closest("button")) {
      event.preventDefault();
      spaceDown = true;
    }
  }, options);
  window.addEventListener("keyup", event => {
    if (event.code === "Space") spaceDown = false;
  }, options);
  window.addEventListener("blur", () => { spaceDown = false; }, options);
  window.addEventListener("resize", sizePreview, options);
}

function isBackdrop(event) {
  const rect = cropDialog.getBoundingClientRect();
  return event.target === cropDialog && (
    event.clientX < rect.left || event.clientX >= rect.right ||
    event.clientY < rect.top || event.clientY >= rect.bottom
  );
}
cropDialog.addEventListener("pointerdown", event => {
  backdropPointer = event.button === 0 && !gesture && isBackdrop(event) ? event.pointerId : null;
});
cropDialog.addEventListener("pointerup", event => {
  const close = backdropPointer === event.pointerId && !gesture && isBackdrop(event);
  backdropPointer = null;
  if (close && !$("#cropCancel").disabled) cropDialog.close();
});
cropDialog.addEventListener("pointercancel", () => { backdropPointer = null; });
cropDialog.addEventListener("close", () => {
  if (cropDialog.open) return;
  previewRequest++;
  const pointer = gesture?.id;
  picture = selection = gesture = null;
  if (pointer !== undefined && cropView.hasPointerCapture(pointer)) cropView.releasePointerCapture(pointer);
  cropKeys?.abort();
  cropKeys = null;
  spaceDown = false;
  backdropPointer = null;
  fitPending = false;
  cropBox.hidden = true;
  cropImage.onload = cropImage.onerror = null;
  cropImage.removeAttribute("src");
});
$("#cropFit").onclick = () => fitCrop();
$("#cropActual").onclick = () => fitCrop(true);
$("#cropReopen").onclick = () => {
  if (picture) openSeal(picture, true);
};
$("#cropCancel").onclick = () => cropDialog.close();
async function saveCrop(asNew) {
  if (!picture || !selection) return;
  const {token, id, version} = picture;
  const request = previewRequest;
  $("#cropSave").disabled = $("#cropCopy").disabled = $("#cropCancel").disabled = true;
  const preventCancel = event => event.preventDefault();
  cropDialog.addEventListener("cancel", preventCancel);
  try {
    const result = await api.save_seal_crop(token, id, version, selection, asNew);
    if (result.snapshot) applySnapshot(result.snapshot);
    if (request !== previewRequest) return;
    if (result.status === "saved") cropDialog.close();
    else $("#cropStatus").textContent = result.message || "选区已过期，请重新打开";
  } catch {
    $("#cropStatus").textContent = "裁剪保存失败，请重试";
  } finally {
    cropDialog.removeEventListener("cancel", preventCancel);
    $("#cropCancel").disabled = false;
    if (cropDialog.open) $("#cropSave").disabled = $("#cropCopy").disabled = false;
  }
}
$("#cropSave").onclick = () => saveCrop(false);
$("#cropCopy").onclick = () => saveCrop(true);
const sealPageDialog = $("#sealPageDialog");
$("#sealPage").onclick = () => {
  $("#sealPageNumber").max = current.seals.pages;
  $("#sealPageRange").textContent = "页码范围：1–" + current.seals.pages;
  $("#sealPageNumber").value = "";
  sealPageDialog.showModal();
};
$("#cancelSealPage").onclick = () => sealPageDialog.close();
$("#sealPageForm").onsubmit = event => {
  event.preventDefault();
  sealPageDialog.close();
  openSeal(null, true, $("#sealPageNumber").valueAsNumber);
};

window.addEventListener("pywebviewready", connect);
connect();
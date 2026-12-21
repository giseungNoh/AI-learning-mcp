"use strict";
/* Record timeline, filters, tags, study card and record detail.
   Loaded after app.js and uses its helpers: $, state, api, date, element, showNotice,
   parseMaybeJson, fieldLabel. */

const KINDS = {
  features: "기능",
  decisions: "설계 결정",
  debug_attempts: "오류 해결",
  reviews: "리뷰",
  daily_reviews: "일간 리뷰",
  concepts: "개념",
};
const STATUS_LABELS = {
  active: "진행 중", completed: "완료", abandoned: "중단", open: "미해결", resolved: "해결",
  confirmed: "확인됨", rejected: "기각", verified: "검증됨", draft: "초안",
};
const OWNERSHIP_AREAS = {
  requirements: "요구사항", architecture: "설계", implementation: "구현", debugging: "디버깅", testing: "테스트",
};
const OWNERSHIP_LABELS = {
  "human-led": ["내가 주도", "human"],
  "shared": ["함께 진행", "shared"],
  "ai-led-verified": ["AI 주도 · 내가 검증", "verified"],
  "ai-led-unverified": ["AI 주도 · 미검증", "unverified"],
};
const EXTRA_LABELS = {
  study_meta_json: "학습 자료", before_after_flow: "변경 전 → 후", concepts: "핵심 개념", key_changes: "바뀐 코드",
  tags: "태그", role_split: "역할 분리", user_decided: "내가 결정", ai_generated: "AI가 구현",
  user_refined: "내가 다듬음", unresolved_questions: "더 생각해 볼 질문", name: "이름", intuition: "한 줄 설명",
  explanation: "자세한 설명", example: "예시", pitfalls: "주의할 점", code_location: "코드 위치",
  code_snippet: "코드", known_lang_comparison: "아는 언어와 비교", label: "주도", confidence: "확신도",
  evidence_refs: "근거", file: "파일", what_changed: "무엇이 바뀌었나", why: "왜", code: "코드",
  decided_by: "결정한 사람", feature_id: "기능 ID", concept_type: "개념 종류", category: "분류",
  decisions: "결정", development_concepts: "개발 개념", cs_concepts: "CS 개념", weaknesses: "보강할 부분",
  review_candidates: "복습 후보", user_reasoning: "내 판단 근거", canonical_id: "개념 ID",
  why_it_appeared: "등장한 이유", connection_to_today: "오늘 작업과의 연결", related_concepts: "관련 개념",
  related_cs_concepts: "관련 CS 개념", concept: "개념", url: "주소", publisher: "출처", source_type: "자료 종류",
  topic_key: "주제", parent_concept_id: "상위 개념", snapshot_at: "스냅샷 시각", project_slug: "프로젝트 식별자",
};
const HIDDEN_KEYS = new Set(["owner_id", "device_id"]);
const CODE_KEYS = new Set(["code", "code_snippet", "diff"]);
const DATE_KEYS = /(_at|^review_date)$/;

const timeline = { items: [], kinds: new Set(), tag: "", query: "", shown: 30 };

/* ---------- Small helpers ---------- */

function label(key) {
  return EXTRA_LABELS[key] || fieldLabel(key).replace(/_json$/, "");
}

// Reviews written before the prompt change carry refs such as "[event:7, event:8]" inside prose.
function clean(text) {
  return String(text ?? "").replace(/\s*\[(?:[\w.-]+:[\w:./-]+(?:,\s*)?)+\]/g, "").trim();
}

function paragraphs(text, className) {
  const wrap = element("div", undefined, className);
  for (const block of clean(text).split(/\n{2,}/)) {
    if (block.trim()) wrap.append(element("p", block.trim()));
  }
  return wrap;
}

function bulletList(items, ordered = false) {
  const list = element(ordered ? "ol" : "ul");
  for (const item of items) list.append(element("li", clean(item)));
  return list;
}

// "1. ...\n2. ..." becomes a numbered list; anything else stays a paragraph.
function steps(text) {
  const lines = clean(text).split("\n").map(line => line.trim()).filter(Boolean);
  const numbered = lines.length > 1 && lines.every(line => /^\d+[.)]\s/.test(line));
  return numbered ? bulletList(lines.map(line => line.replace(/^\d+[.)]\s*/, "")), true) : paragraphs(text);
}

function badge(text, variant) {
  return element("span", text, `badge${variant ? ` badge-${variant}` : ""}`);
}

function codeBlock(code, caption) {
  const box = element("figure", undefined, "code-block");
  const head = element("figcaption");
  head.append(element("span", caption || "코드"));
  const copy = element("button", "복사", "copy-button");
  copy.type = "button";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(code);
      copy.textContent = "복사됨";
    } catch {
      copy.textContent = "복사 실패";
    }
    setTimeout(() => { copy.textContent = "복사"; }, 1500);
  });
  head.append(copy);
  const pre = element("pre");
  pre.append(element("code", code));
  box.append(head, pre);
  return box;
}

function labeled(title, node) {
  const row = element("div", undefined, "labeled");
  row.append(element("h4", title), node);
  return row;
}

function sourceList(sources) {
  const list = element("ul", undefined, "source-list");
  for (const source of sources) {
    const item = element("li");
    let url;
    try { url = new URL(source.url); } catch { url = null; }
    if (url && ["https:", "http:"].includes(url.protocol)) {
      const link = element("a", source.title || source.url);
      link.href = url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      item.append(link);
    } else {
      item.append(element("span", source.title || String(source.url || "")));
    }
    if (source.publisher) item.append(element("span", ` · ${source.publisher}`, "muted"));
    if (source.reason) item.append(element("p", clean(source.reason), "hint"));
    list.append(item);
  }
  return list;
}

function ownershipTable(ownership) {
  const table = element("table", undefined, "ownership-table");
  const head = element("tr");
  for (const title of ["영역", "누가 주도했나", "확신도", "그렇게 본 이유"]) {
    const th = element("th", title);
    th.scope = "col";
    head.append(th);
  }
  const thead = element("thead");
  thead.append(head);
  const body = element("tbody");
  for (const [area, areaLabel] of Object.entries(OWNERSHIP_AREAS)) {
    const entry = ownership[area];
    if (!entry || typeof entry !== "object") continue;
    const [text, variant] = OWNERSHIP_LABELS[entry.label] || [String(entry.label || "—"), "unverified"];
    const row = element("tr");
    const who = element("td");
    who.append(badge(text, variant));
    const confidence = Math.max(0, Math.min(1, Number(entry.confidence) || 0));
    const meter = element("td", undefined, "confidence");
    const bar = element("span", undefined, "meter");
    bar.style.setProperty("--value", `${Math.round(confidence * 100)}%`);
    bar.setAttribute("role", "img");
    bar.setAttribute("aria-label", `확신도 ${Math.round(confidence * 100)}%`);
    meter.append(bar, element("span", `${Math.round(confidence * 100)}%`));
    row.append(element("th", areaLabel), who, meter, element("td", clean(entry.reason)));
    row.firstChild.scope = "row";
    body.append(row);
  }
  table.append(thead, body);
  const wrap = element("div", undefined, "table-scroll");
  wrap.append(table);
  return wrap;
}

function isOwnership(value) {
  return Object.keys(OWNERSHIP_AREAS).some(area => value[area] && typeof value[area] === "object" && "label" in value[area]);
}

/* ---------- Generic record detail: structured values, never raw JSON ---------- */

function normalize(value, key) {
  if (typeof value !== "string") return value;
  const text = value.trim();
  if (key.endsWith("_json") || /^[[{]/.test(text)) {
    try { return JSON.parse(text); } catch { return value; }
  }
  return value;
}

function renderObject(object) {
  const list = element("dl", undefined, "kv");
  for (const [key, value] of Object.entries(object)) {
    if (HIDDEN_KEYS.has(key) || value === null || value === undefined || value === "") continue;
    if (Array.isArray(value) && !value.length) continue;
    const row = element("div");
    const dd = element("dd");
    dd.append(renderValue(value, key));
    row.append(element("dt", label(key)), dd);
    list.append(row);
  }
  return list;
}

function renderValue(raw, key) {
  const value = normalize(raw, key);
  if (value === null || value === undefined || value === "") return element("span", "—", "muted");
  if (Array.isArray(value)) {
    if (!value.length) return element("span", "없음", "muted");
    if (value.every(item => item === null || typeof item !== "object")) return bulletList(value.map(String));
    if (value.every(item => item && typeof item === "object" && "url" in item)) return sourceList(value);
    const cards = element("div", undefined, "kv-cards");
    for (const item of value) {
      cards.append(item && typeof item === "object" ? renderObject(item) : element("p", String(item)));
    }
    return cards;
  }
  if (typeof value === "object") return isOwnership(value) ? ownershipTable(value) : renderObject(value);
  if (key === "verified") return badge(Number(value) ? "확인됨" : "확인 대기", Number(value) ? "human" : "unverified");
  if (key === "status" || key === "review_state") return element("span", STATUS_LABELS[value] || String(value));
  if (key === "decided_by") return element("span", { human: "나", ai: "AI", shared: "함께" }[value] || String(value));
  if (key === "label" && OWNERSHIP_LABELS[value]) return badge(...OWNERSHIP_LABELS[value]);
  if (key === "confidence" && typeof value === "number") return element("span", `${Math.round(value * 100)}%`);
  if (DATE_KEYS.test(key) && !Number.isNaN(new Date(value).valueOf())) return element("span", date(value));
  if (CODE_KEYS.has(key)) return codeBlock(String(value));
  if (key === "code_flow") return steps(String(value));
  return paragraphs(String(value));
}

function renderDetail(record, item) {
  const wrap = element("div", undefined, "detail-pretty");
  if (item.feature_id && item.kind !== "features") {
    const open = element("button", "이 기록이 속한 기능의 학습 카드 보기", "outline-button");
    open.type = "button";
    open.addEventListener("click", () => openStudyCard(item.feature_id, item.device_id));
    wrap.append(open);
  }
  const flat = {};
  for (const [key, raw] of Object.entries(record)) {
    const value = normalize(raw, key);
    // The study material is shown as its own top-level rows, not as one nested blob.
    if (key === "study_meta_json" && value && typeof value === "object") Object.assign(flat, value);
    else flat[key] = value;
  }
  wrap.append(renderObject(flat));
  return wrap;
}

/* ---------- Study card ---------- */

function cardSection(container, title, lead) {
  const section = element("section", undefined, "study-section");
  section.append(element("h3", title));
  if (lead) section.append(element("p", lead, "hint section-lead"));
  container.append(section);
  return section;
}

function conceptCard(concept) {
  const card = element("article", undefined, "concept-card");
  card.append(element("h4", concept.name));
  if (concept.intuition) card.append(element("p", clean(concept.intuition), "concept-intuition"));
  if (concept.explanation) card.append(labeled("자세히", paragraphs(concept.explanation)));
  if (concept.example) card.append(labeled("예시", paragraphs(concept.example, "example")));
  if (concept.code_snippet) card.append(labeled("이 코드에서", codeBlock(concept.code_snippet, clean(concept.code_location) || "코드")));
  else if (concept.code_location) card.append(labeled("코드 위치", element("p", clean(concept.code_location))));
  if (concept.pitfalls) card.append(labeled("주의할 점", paragraphs(concept.pitfalls)));
  if (concept.known_lang_comparison) card.append(labeled("아는 언어와 비교", paragraphs(concept.known_lang_comparison)));
  return card;
}

function renderStudyCard(card) {
  const feature = card.feature;
  const review = card.review;
  const meta = review ? parseMaybeJson(review.study_meta_json, {}) : {};
  const wrap = element("div", undefined, "study-card");

  const chips = element("div", undefined, "meta-chips");
  chips.append(badge(STATUS_LABELS[feature.status] || feature.status || "상태 없음", feature.status === "completed" ? "human" : "shared"));
  if (feature.project_name) chips.append(badge(feature.project_name));
  if (feature.branch) chips.append(badge(`브랜치 ${feature.branch}`));
  const from = (feature.baseline_commit || "").slice(0, 7);
  const to = (feature.end_commit || "").slice(0, 7);
  if (from) chips.append(badge(to && to !== from ? `커밋 ${from} → ${to}` : `커밋 ${from}`));
  if (feature.started_at) chips.append(badge(date(feature.started_at)));
  for (const tag of meta.tags || []) chips.append(element("span", `#${tag}`, "tag"));
  wrap.append(chips);

  const overview = cardSection(wrap, "한눈에 보기");
  overview.append(labeled("목표", paragraphs(feature.goal || "목표가 기록되지 않았습니다.")));
  if (review && review.summary) overview.append(labeled("무엇을 했나", paragraphs(review.summary)));
  const conditions = parseMaybeJson(feature.success_conditions_json, []);
  if (conditions.length) overview.append(labeled("완료 조건", bulletList(conditions)));

  if (!review) {
    const pending = cardSection(wrap, "AI 리뷰가 아직 없습니다");
    pending.classList.add("callout");
    pending.append(element("p", feature.status === "completed"
      ? "작업은 완료됐지만 리뷰가 아직 만들어지지 않았습니다. 백그라운드 워커가 변경 코드와 기록을 읽어 요약, 핵심 개념, 참고 자료를 채웁니다. 오래 비어 있다면 워커가 실행 중인지, 리뷰 작업이 실패하지 않았는지 확인해 주세요."
      : "작업이 아직 진행 중입니다. 완료 처리(complete_feature)를 하면 백그라운드 워커가 요약, 핵심 개념, 참고 자료를 채웁니다."));
  }

  if (review && (meta.before_after_flow || review.code_flow)) {
    const change = cardSection(wrap, "무엇이 어떻게 바뀌었나");
    const flow = clean(meta.before_after_flow || "");
    const split = flow.match(/이전\s*:\s*([\s\S]*?)(?:→\s*)?이후\s*:\s*([\s\S]*)/);
    if (split) {
      const grid = element("div", undefined, "before-after");
      for (const [title, text, variant] of [["이전", split[1], "before"], ["이후", split[2], "after"]]) {
        const box = element("div", undefined, `flow-box flow-${variant}`);
        box.append(element("h4", title), paragraphs(text));
        grid.append(box);
      }
      change.append(grid);
    } else if (flow) {
      change.append(paragraphs(flow));
    }
    if (review.code_flow) change.append(labeled("실행 흐름", steps(review.code_flow)));
  }

  const changes = (meta.key_changes || []).filter(item => item && item.file);
  if (changes.length) {
    const code = cardSection(wrap, "바뀐 코드", "실제 변경에서 가져온 코드입니다. 오른쪽 위 버튼으로 복사할 수 있습니다.");
    for (const item of changes) {
      const block = element("div", undefined, "change-item");
      if (item.what_changed) block.append(element("p", clean(item.what_changed), "change-what"));
      if (item.why) block.append(element("p", `왜: ${clean(item.why)}`, "hint"));
      if (item.code) block.append(codeBlock(item.code, item.file));
      else block.append(element("p", item.file, "hint"));
      code.append(block);
    }
  }

  const concepts = (meta.concepts || []).filter(item => item && item.name);
  if (concepts.length) {
    const section = cardSection(wrap, "알아야 할 개념", "이 변경을 이해하는 데 필요한 개념을 처음부터 설명합니다.");
    for (const concept of concepts) section.append(conceptCard(concept));
  }

  const split = meta.role_split || {};
  const decided = (split.user_decided && split.user_decided.length) ? split.user_decided : parseMaybeJson(feature.user_owned_scope_json, []);
  const delegated = (split.ai_generated && split.ai_generated.length) ? split.ai_generated : parseMaybeJson(feature.ai_allowed_scope_json, []);
  const refined = split.user_refined || [];
  const ownership = review ? parseMaybeJson(review.ownership_json, null) : null;
  if (decided.length || delegated.length || refined.length || ownership) {
    const who = cardSection(wrap, "누가 무엇을 했나");
    const grid = element("div", undefined, "role-grid");
    for (const [title, items] of [["내가 설계·결정", decided], ["AI에게 맡김", delegated], ["내가 검수·수정", refined]]) {
      if (!items.length) continue;
      const box = element("div", undefined, "flow-box");
      box.append(element("h4", title), bulletList(items));
      grid.append(box);
    }
    if (grid.childElementCount) who.append(grid);
    if (ownership && isOwnership(ownership)) who.append(labeled("영역별 기여도", ownershipTable(ownership)));
  }

  if (card.decisions && card.decisions.length) {
    const section = cardSection(wrap, "설계 결정");
    for (const decision of card.decisions) {
      const box = element("div", undefined, "change-item");
      box.append(element("p", clean(decision.question), "change-what"));
      box.append(element("p", `선택: ${clean(decision.chosen_option)}`));
      if (decision.reason) box.append(element("p", `이유: ${clean(decision.reason)}`, "hint"));
      section.append(box);
    }
  }
  if (card.debug_attempts && card.debug_attempts.length) {
    const section = cardSection(wrap, "디버깅 과정");
    for (const attempt of card.debug_attempts) {
      const box = element("div", undefined, "change-item");
      box.append(element("p", clean(attempt.symptom), "change-what"));
      const hypotheses = parseMaybeJson(attempt.hypotheses_json, []);
      if (hypotheses.length) box.append(labeled("가설", bulletList(hypotheses)));
      if (attempt.verification) box.append(element("p", `확인: ${clean(attempt.verification)}`));
      if (attempt.outcome) box.append(element("p", `결과: ${clean(attempt.outcome)}`, "hint"));
      section.append(box);
    }
  }

  if (review) {
    const alternatives = parseMaybeJson(review.alternatives_json, []);
    if (alternatives.length) cardSection(wrap, "검토한 대안").append(bulletList(alternatives));
    const weaknesses = parseMaybeJson(review.weaknesses_json, []);
    if (weaknesses.length) cardSection(wrap, "아직 부족한 부분").append(bulletList(weaknesses));

    const topics = parseMaybeJson(review.next_topics_json, []);
    const sources = parseMaybeJson(review.official_sources_json, []);
    const used = new Set();
    if (topics.length) {
      const next = cardSection(wrap, "다음에 공부할 것");
      topics.forEach((topic, index) => {
        const box = element("div", undefined, "change-item");
        box.append(element("p", clean(topic), "change-what"));
        const matched = sources.filter(source => source.topic_key === `next-topic:${index}`);
        matched.forEach(source => used.add(source));
        if (matched.length) box.append(sourceList(matched));
        next.append(box);
      });
    }
    const rest = sources.filter(source => !used.has(source));
    if (rest.length) cardSection(wrap, "참고한 공식 자료").append(sourceList(rest));
    const questions = meta.unresolved_questions || [];
    if (questions.length) cardSection(wrap, "더 생각해 볼 질문").append(bulletList(questions));
  }

  if (card.github_activities && card.github_activities.length) {
    const section = cardSection(wrap, "연결된 GitHub 커밋 · PR");
    section.append(sourceList(card.github_activities.slice(0, 5).map(a => ({ url: a.html_url, title: a.title }))));
  }
  return wrap;
}

function showDialog(title, node) {
  $("detail-title").textContent = String(title).slice(0, 110);
  $("detail-content").replaceChildren(node);
  const dialog = $("detail-dialog");
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

function deviceParam(deviceId) {
  return deviceId ? `?${new URLSearchParams({ device_id: deviceId })}` : "";
}

async function openStudyCard(featureId, deviceId) {
  const epoch = state.epoch;
  try {
    const card = await api(`/api/features/${encodeURIComponent(featureId)}/study-card${deviceParam(deviceId)}`);
    if (epoch !== state.epoch || !state.user) return;
    showDialog(`${card.feature.title || card.feature.id} · 학습 카드`, renderStudyCard(card));
  } catch (error) {
    showNotice(error.message, true);
  }
}

async function openRecord(item) {
  if ((item.kind === "features" || item.kind === "reviews") && item.feature_id) {
    return openStudyCard(item.feature_id, item.device_id);
  }
  const epoch = state.epoch;
  try {
    const data = await api(`/api/records/${encodeURIComponent(item.kind)}/${encodeURIComponent(item.id)}${deviceParam(item.device_id)}`);
    if (epoch !== state.epoch || !state.user) return;
    showDialog(`${KINDS[item.kind]} · ${item.title}`, renderDetail(data.record, item));
  } catch (error) {
    showNotice(error.message, true);
  }
}

/* ---------- Timeline and filters ---------- */

function matches(item, { skipTag = false, skipKind = false } = {}) {
  if (!skipKind && timeline.kinds.size && !timeline.kinds.has(item.kind)) return false;
  if (state.project && item.project_id !== state.project.id) return false;
  if (!skipTag && timeline.tag && !item.tags.includes(timeline.tag)) return false;
  if (timeline.query) {
    const haystack = [item.title, item.detail, item.project_name, ...item.tags].join(" ").toLowerCase();
    if (!timeline.query.toLowerCase().split(/\s+/).every(word => haystack.includes(word))) return false;
  }
  return true;
}

function chip(text, active, onClick, className = "chip") {
  const button = element("button", text, `${className}${active ? " active" : ""}`);
  button.type = "button";
  button.setAttribute("aria-pressed", String(active));
  button.addEventListener("click", onClick);
  return button;
}

function setFilter(change) {
  change();
  timeline.shown = 30;
  renderTimeline();
}

function renderFilters() {
  const kindCounts = {};
  for (const item of timeline.items) {
    if (matches(item, { skipKind: true })) kindCounts[item.kind] = (kindCounts[item.kind] || 0) + 1;
  }
  const kinds = $("kind-chips");
  kinds.replaceChildren(chip("전체", timeline.kinds.size === 0, () => setFilter(() => timeline.kinds.clear())));
  for (const [kind, name] of Object.entries(KINDS)) {
    if (!kindCounts[kind] && !timeline.kinds.has(kind)) continue;
    kinds.append(chip(`${name} ${kindCounts[kind] || 0}`, timeline.kinds.has(kind), () => setFilter(() => {
      if (timeline.kinds.has(kind)) timeline.kinds.delete(kind);
      else timeline.kinds.add(kind);
    })));
  }

  const tagCounts = new Map();
  for (const item of timeline.items) {
    if (!matches(item, { skipTag: true })) continue;
    for (const tag of item.tags) tagCounts.set(tag, (tagCounts.get(tag) || 0) + 1);
  }
  const top = [...tagCounts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "ko")).slice(0, 14).map(([tag]) => tag);
  if (timeline.tag && !top.includes(timeline.tag)) top.unshift(timeline.tag);
  const tags = $("tag-chips");
  tags.replaceChildren(...top.map(tag => chip(`#${tag}`, timeline.tag === tag,
    () => setFilter(() => { timeline.tag = timeline.tag === tag ? "" : tag; }), "chip chip-tag")));
  tags.hidden = top.length === 0;

  const projects = new Map();
  for (const item of timeline.items) {
    if (item.project_id) projects.set(item.project_id, item.project_name || projects.get(item.project_id) || item.project_id);
  }
  if (state.project && !projects.has(state.project.id)) projects.set(state.project.id, state.project.name);
  const select = $("record-project");
  const first = element("option", "모든 프로젝트");
  first.value = "";
  select.replaceChildren(first);
  for (const [id, name] of [...projects.entries()].sort((a, b) => a[1].localeCompare(b[1], "ko"))) {
    const option = element("option", name);
    option.value = id;
    select.append(option);
  }
  select.value = state.project ? state.project.id : "";
}

function timelineRow(item) {
  const row = element("div", undefined, "record-row");
  const kind = element("span", KINDS[item.kind], `kind-badge kind-${item.kind}`);
  const text = element("div", undefined, "record-text");
  const title = element("button", item.title || String(item.id), "row-link");
  title.type = "button";
  title.addEventListener("click", () => openRecord(item));
  text.append(title);
  const facts = [item.project_name, STATUS_LABELS[item.status], item.kind === "features" ? "" : item.detail].filter(Boolean);
  if (facts.length) text.append(element("p", facts.join(" · ")));
  if (item.tags.length) {
    const tags = element("div", undefined, "tag-list");
    for (const tag of item.tags) {
      tags.append(chip(`#${tag}`, timeline.tag === tag, () => setFilter(() => { timeline.tag = tag; }), "tag"));
    }
    text.append(tags);
  }
  const stamp = element("time", date(item.date));
  if (item.date) stamp.dateTime = item.date;
  row.append(kind, text, stamp);
  return row;
}

function renderTimeline() {
  renderFilters();
  const visible = timeline.items.filter(item => matches(item));
  $("record-rows").replaceChildren(...visible.slice(0, timeline.shown).map(timelineRow));
  $("record-count").textContent = `${visible.length}건`;
  $("record-empty").hidden = visible.length !== 0;
  $("record-empty").textContent = timeline.items.length ? "조건에 맞는 기록이 없습니다. 필터를 줄여 보세요." : "아직 기록이 없습니다.";
  $("record-more").hidden = visible.length <= timeline.shown;
  const filtered = timeline.kinds.size || timeline.tag || timeline.query || state.project;
  $("record-reset").hidden = !filtered;
}

// Called by app.js on sign-in, refresh, and when a project row is clicked (state.project is then set).
async function loadRecords() {
  const epoch = ++state.epoch;
  const data = await api("/api/timeline");
  if (epoch !== state.epoch || !state.user) return;
  timeline.items = data.items.map(item => ({ ...item, tags: Array.isArray(item.tags) ? item.tags : [] }));
  timeline.shown = 30;
  renderTimeline();
}

$("record-search").addEventListener("input", event => setFilter(() => { timeline.query = event.target.value.trim(); }));
$("record-project").addEventListener("change", event => setFilter(() => {
  const id = event.target.value;
  state.project = id ? { id, name: event.target.selectedOptions[0].textContent } : null;
}));
$("record-more").addEventListener("click", () => { timeline.shown += 30; renderTimeline(); });
$("record-reset").addEventListener("click", () => setFilter(() => {
  timeline.kinds.clear();
  timeline.tag = "";
  timeline.query = "";
  state.project = null;
  $("record-search").value = "";
}));

// Session bootstrap runs here, after both scripts are loaded, so loadRecords always exists.
api("/api/session").then(data=>data.authenticated?signInView(data):signOutView()).catch(error=>{signOutView();if(!error.message.includes("로그인이 필요"))showNotice(error.message,true);});

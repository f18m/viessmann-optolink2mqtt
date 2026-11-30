// Converts optolink2mqtt configuration files to the latest "config_version".
//
// Each migration edits the original text, rather than re-serializing the parsed YAML, so the
// user's comments, key order and formatting survive and the diff shows only real changes.
// The YAML library is passed in by the caller (the page loads it from a CDN, tests from npm).
//
// To support a new config_version N+1: add the steps converting N to N+1 to MIGRATIONS and
// bump LATEST_VERSION, in the same PR that bumps Config.CONFIG_VERSION in config.py.
// config_version follows the major version of optolink2mqtt: version 1 is the format of the
// 1.x releases, version 2 the one of the 2.x releases.

export const LATEST_VERSION = 2;

// files written before "config_version" existed are version 1
const DEFAULT_VERSION = 1;

// MIGRATIONS[n] lists the steps converting a version n file into a version n+1 one; each
// step edits the text produced by the previous one
const MIGRATIONS = {
  1: [addRegisterType, groupRegisterKeys],
};

// Returns { text, fromVersion, toVersion, notes: [{ level: "info" | "warning" | "error", message }] }.
// Throws an Error when the input is not a YAML mapping that can be upgraded.
export function upgradeConfig(text, YAML) {
  const notes = [];
  const fromVersion = readVersion(parse(text, YAML));
  if (fromVersion > LATEST_VERSION) {
    throw new Error(
      `config_version ${fromVersion} is newer than the latest version known to this tool (${LATEST_VERSION})`,
    );
  }
  for (let v = fromVersion; v < LATEST_VERSION; v++) {
    for (const step of MIGRATIONS[v]) {
      const doc = parse(text, YAML);
      const edits = [];
      step(text, doc, YAML, edits, notes);
      text = applyEdits(text, edits);
    }
    const doc = parse(text, YAML);
    const edits = [];
    setVersion(text, doc, v + 1, edits);
    text = applyEdits(text, edits);
  }
  return { text, fromVersion, toVersion: LATEST_VERSION, notes };
}

// ---------------------------------------------------------------------------
// Migrations
// ---------------------------------------------------------------------------

// Version 2, step 1: the register "type" (int, float, enum, datetime_bcd), defaulting to int:
//  - a scale_factor other than 1 requires "type: float";
//  - an "enum" dictionary requires "type: enum", and a scale_factor other than 1 is no longer
//    allowed with it (version 1 ignored the scale factor of enum registers).
function addRegisterType(text, doc, YAML, edits, notes) {
  const registers = doc.contents.get("registers_poll_list", true);
  if (!YAML.isSeq(registers)) {
    return;
  }
  registers.items.forEach((reg, i) => {
    if (!YAML.isMap(reg)) {
      return;
    }
    const name = `register '${reg.get("name") ?? `#${i + 1}`}'`;
    if (reg.has("type")) {
      notes.push({ level: "info", message: `${name}: already has a "type", left unchanged` });
      return;
    }
    if (hasMergeKey(reg)) {
      notes.push({
        level: "warning",
        message: `${name}: uses a YAML merge key ("<<"); check that the merged keys get the right "type"`,
      });
    }

    const scalePair = findPair(reg, "scale_factor", YAML);
    const scale = scalePair ? Number(scalePair.value?.value) : 1;
    let type = null;
    if (reg.has("enum")) {
      type = "enum";
      if (scale !== 1) {
        if (removePairLine(text, reg, scalePair, edits)) {
          notes.push({
            level: "info",
            message: `${name}: removed "scale_factor: ${scalePair.value.value}", which version 1 ignored for enum registers`,
          });
        } else {
          notes.push({
            level: "error",
            message: `${name}: remove "scale_factor" by hand, it is not allowed for enum registers`,
          });
        }
      }
    } else if (Number.isNaN(scale)) {
      notes.push({ level: "error", message: `${name}: "scale_factor" is not a number` });
      return;
    } else if (scale !== 1) {
      type = "float";
    }

    if (type === null) {
      return; // "type: int" is the default, nothing to add
    }
    if (insertPairAfter(text, reg, "length", `type: ${type}`, YAML, edits)) {
      notes.push({ level: "info", message: `${name}: added "type: ${type}"` });
    } else {
      notes.push({ level: "error", message: `${name}: add "type: ${type}" by hand` });
    }
  });
}

// Version 2, step 2: the keys of each register entry are grouped into two sections, next to
// "name" and "ha_discovery":
//  - "register": what the device register is: "address" (was "register"), "length", "type",
//    "signed", "scale_factor", "enum", "writable";
//  - "processing": what optolink2mqtt does with it: "sampling_period_seconds", "byte_filter".
// The moved keys keep their order, value, trailing comments, and the comment lines right above them.
const V2_SECTIONS = {
  register: {
    register: "address",
    length: "length",
    type: "type",
    signed: "signed",
    scale_factor: "scale_factor",
    enum: "enum",
    writable: "writable",
  },
  processing: {
    sampling_period_seconds: "sampling_period_seconds",
    byte_filter: "byte_filter",
  },
};

function groupRegisterKeys(text, doc, YAML, edits, notes) {
  const registers = doc.contents.get("registers_poll_list", true);
  if (!YAML.isSeq(registers)) {
    return;
  }
  registers.items.forEach((reg, i) => {
    if (!YAML.isMap(reg)) {
      return;
    }
    const name = `register '${reg.get("name") ?? `#${i + 1}`}'`;
    if (YAML.isMap(reg.get("register", true)) || reg.has("processing")) {
      notes.push({ level: "info", message: `${name}: already has the "register" and "processing" sections, left unchanged` });
      return;
    }
    if (reg.flow) {
      notes.push({ level: "error", message: `${name}: written as a flow mapping ({...}); move its keys into "register" and "processing" by hand` });
      return;
    }
    if (hasMergeKey(reg)) {
      notes.push({
        level: "warning",
        message: `${name}: uses a YAML merge key ("<<"); move the merged keys into "register" and "processing" by hand`,
      });
    }

    const keyStart = reg.items[0].key.range[0];
    const indent = keyStart - lineStart(text, keyStart);
    const moved = { register: [], processing: [] };
    let firstLine = null;
    for (const [idx, pair] of reg.items.entries()) {
      if (!YAML.isScalar(pair.key)) {
        continue;
      }
      const section = Object.keys(V2_SECTIONS).find((sec) => pair.key.value in V2_SECTIONS[sec]);
      if (section === undefined) {
        continue;
      }
      if (idx === 0) {
        // e.g. "- sampling_period_seconds: 10": the key shares its line with the list item dash
        notes.push({
          level: "error",
          message: `${name}: starts with "${pair.key.value}" instead of "name"; move its keys into "register" and "processing" by hand`,
        });
        return;
      }
      const span = pairSpan(text, pair, indent);
      const newKey = V2_SECTIONS[section][pair.key.value];
      let body = text.slice(span.start, span.end);
      const k = pair.key.range[0] - span.start;
      body = body.slice(0, k) + newKey + body.slice(pair.key.range[1] - span.start);
      moved[section].push(body.replace(/^(?=.)/gm, "  "));
      edits.push({ start: span.start, end: span.end + 1, insert: "" });
      firstLine = firstLine === null ? span.start : Math.min(firstLine, span.start);
      if (newKey !== pair.key.value) {
        notes.push({ level: "info", message: `${name}: renamed "${pair.key.value}" to "${section}.${newKey}"` });
      }
    }
    if (firstLine === null) {
      notes.push({ level: "warning", message: `${name}: has none of the keys moved into "register" and "processing"` });
      return;
    }

    let block = "";
    for (const section of Object.keys(moved)) {
      if (moved[section].length > 0) {
        block += `${" ".repeat(indent)}${section}:\n${moved[section].join("\n")}\n`;
      }
    }
    // inserted right before the first moved key (and its comments), so it never overlaps a removal
    edits.push({ start: firstLine, end: firstLine, insert: block, before: true });
    notes.push({ level: "info", message: `${name}: moved its keys into "register" and "processing"` });
  });
}

// Returns the text range of the lines holding "pair" of a block mapping, with the comment
// lines right above it (at the same indentation, with no blank line in between).
// "end" is the offset of the newline ending the last line.
function pairSpan(text, pair, indent) {
  let start = lineStart(text, pair.key.range[0]);
  const valueEnd = pair.value ? pair.value.range[1] : pair.key.range[1];
  // range[1] may sit right after the trailing newline of a block value
  let end = lineEnd(text, text[valueEnd - 1] === "\n" ? valueEnd - 1 : valueEnd);
  while (start > 0) {
    const prev = lineStart(text, start - 1);
    const line = text.slice(prev, start - 1);
    if (!/^\s*#/.test(line) || line.search(/\S/) !== indent) {
      break;
    }
    start = prev;
  }
  return { start, end };
}

// ---------------------------------------------------------------------------
// Helpers: parsing and text edits
// ---------------------------------------------------------------------------

function parse(text, YAML) {
  // optolink2mqtt reads its config with PyYAML, which implements YAML 1.1
  const doc = YAML.parseDocument(text, { version: "1.1" });
  if (doc.errors.length > 0) {
    throw new Error(`invalid YAML: ${doc.errors[0].message}`);
  }
  if (!YAML.isMap(doc.contents) || doc.contents.flow) {
    throw new Error("the configuration must be a YAML mapping, with keys like 'optolink' and 'mqtt'");
  }
  return doc;
}

function readVersion(doc) {
  const v = doc.contents.get("config_version");
  if (v === undefined) {
    return DEFAULT_VERSION;
  }
  if (!Number.isInteger(v) || v < 1) {
    throw new Error(`invalid config_version '${v}': expected a positive integer`);
  }
  return v;
}

function setVersion(text, doc, version, edits) {
  const pair = doc.contents.items.find((p) => p.key?.value === "config_version");
  if (pair) {
    const [start, end] = pair.value.range;
    edits.push({ start, end, insert: String(version) });
  } else {
    // add it right before the first top-level key, after any header comment
    const start = lineStart(text, doc.contents.items[0].key.range[0]);
    edits.push({ start, end: start, insert: `config_version: ${version}\n\n` });
  }
}

// YAML 1.1 parses the "<<" merge key as a Symbol, which map.has("<<") does not match
function hasMergeKey(map) {
  return map.items.some((p) => p.key?.value === "<<" || p.key?.value?.description === "<<");
}

function findPair(map, key, YAML) {
  return map.items.find((p) => YAML.isScalar(p.key) && p.key.value === key);
}

// Inserts "line" as a new key of the block mapping "map", on the line after the "afterKey" key
// (or after the last key if missing). Returns false if the mapping cannot be edited safely.
function insertPairAfter(text, map, afterKey, line, YAML, edits) {
  if (map.flow || map.items.length === 0) {
    return false;
  }
  const pair = findPair(map, afterKey, YAML) ?? map.items[map.items.length - 1];
  const keyStart = pair.key.range[0];
  const indent = keyStart - lineStart(text, keyStart);
  const valueEnd = pair.value ? pair.value.range[1] : pair.key.range[1];
  const at = lineEnd(text, valueEnd);
  edits.push({ start: at, end: at, insert: `\n${" ".repeat(indent)}${line}` });
  return true;
}

// Removes the line holding "pair", if the pair is alone on its line. Returns false otherwise.
function removePairLine(text, map, pair, edits) {
  if (map.flow) {
    return false;
  }
  const start = lineStart(text, pair.key.range[0]);
  if (text.slice(start, pair.key.range[0]).trim() !== "") {
    return false; // e.g. "- scale_factor: 2", the first key of a list item
  }
  const end = lineEnd(text, pair.value.range[1]);
  if (lineStart(text, pair.value.range[1]) !== start) {
    return false; // value spanning several lines
  }
  edits.push({ start, end: Math.min(end + 1, text.length), insert: "" });
  return true;
}

function lineStart(text, offset) {
  return text.lastIndexOf("\n", offset - 1) + 1;
}

function lineEnd(text, offset) {
  const i = text.indexOf("\n", offset);
  return i < 0 ? text.length : i;
}

function applyEdits(text, edits) {
  // apply from the end, so earlier offsets stay valid; at the same offset, apply removals
  // before the insertions flagged "before", so the inserted text lands in front of them
  edits.sort((a, b) => b.start - a.start || Number(Boolean(a.before)) - Number(Boolean(b.before)));
  for (const e of edits) {
    text = text.slice(0, e.start) + e.insert + text.slice(e.end);
  }
  return text;
}

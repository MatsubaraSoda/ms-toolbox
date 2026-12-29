/** 从尚未闭合的 JSON 对象文本里取顶层字符串字段已到达的部分（纯函数，单遍扫描，永不抛错） */

const ESCAPES: Record<string, string> = { b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" };

/** 嵌套层级与字符串内容里的同名伪键不会命中；取不到返回空串 */
export function extractPartialStringField(rawJson: string, key: string): string {
  let i = 0;
  let depth = 0;
  let expectKey = false;

  /** i 指向开引号；返回时指向闭引号，未闭合则到末尾 */
  const readString = (capture: boolean): string => {
    let out = "";
    for (i++; i < rawJson.length; i++) {
      const ch = rawJson[i];
      if (ch === '"') break;
      if (ch !== "\\") {
        if (capture) out += ch;
        continue;
      }
      const next = rawJson[++i];
      // 末尾悬挂的反斜杠
      if (next === undefined) break;
      if (!capture) continue;
      if (next !== "u") {
        out += ESCAPES[next] ?? next;
        continue;
      }
      const hex = rawJson.slice(i + 1, i + 5);
      // 半截 \uXXXX
      if (!/^[0-9a-fA-F]{4}$/.test(hex)) break;
      out += String.fromCharCode(parseInt(hex, 16));
      i += 4;
    }
    // 代理对只到了一半时先不显示
    return out.replace(/[\uD800-\uDBFF]$/, "");
  };

  for (; i < rawJson.length; i++) {
    const ch = rawJson[i];
    if (ch === "{" || ch === "[") {
      depth++;
      expectKey = ch === "{" && depth === 1;
    } else if (ch === "}" || ch === "]") {
      depth--;
      expectKey = false;
    } else if (ch === "," && depth === 1) {
      expectKey = true;
    } else if (ch === '"') {
      if (depth !== 1 || !expectKey) {
        readString(false);
        continue;
      }
      const name = readString(true);
      expectKey = false;
      while (++i < rawJson.length && /[\s:]/.test(rawJson[i]));
      if (name === key && rawJson[i] === '"') return readString(true);
      if (rawJson[i] === '"') readString(false);
      else i--;
    }
  }
  return "";
}

/** 从尚未闭合的 JSON 对象文本里取首个顶层非空字符串字段已到达的部分（供通用外部工具流式摘要使用） */
export function extractFirstPartialStringField(rawJson: string): string {
  let i = 0;
  let depth = 0;
  let expectKey = false;

  const readString = (capture: boolean): string => {
    let out = "";
    for (i++; i < rawJson.length; i++) {
      const ch = rawJson[i];
      if (ch === '"') break;
      if (ch !== "\\") {
        if (capture) out += ch;
        continue;
      }
      const next = rawJson[++i];
      if (next === undefined) break;
      if (!capture) continue;
      if (next !== "u") {
        out += ESCAPES[next] ?? next;
        continue;
      }
      const hex = rawJson.slice(i + 1, i + 5);
      if (!/^[0-9a-fA-F]{4}$/.test(hex)) break;
      out += String.fromCharCode(parseInt(hex, 16));
      i += 4;
    }
    return out.replace(/[\uD800-\uDBFF]$/, "");
  };

  for (; i < rawJson.length; i++) {
    const ch = rawJson[i];
    if (ch === "{" || ch === "[") {
      depth++;
      expectKey = ch === "{" && depth === 1;
    } else if (ch === "}" || ch === "]") {
      depth--;
      expectKey = false;
    } else if (ch === "," && depth === 1) {
      expectKey = true;
    } else if (ch === '"') {
      if (depth !== 1 || !expectKey) {
        readString(false);
        continue;
      }
      readString(false);
      expectKey = false;
      while (++i < rawJson.length && /[\s:]/.test(rawJson[i]));
      if (rawJson[i] === '"') {
        const value = readString(true);
        if (value.trim().length > 0) return value;
      } else {
        i--;
      }
    }
  }
  return "";
}

/** 布尔开关是否已写成 true；字符串内的同名文本带转义引号，不会匹配 */
export function hasTrueFlag(rawJson: string, key: string): boolean {
  return new RegExp(`"${key}"\\s*:\\s*true`).test(rawJson);
}

/* ============ markdown.js — 自包含 Markdown 渲染器（无 CDN 依赖） ============
 * 局域网部署不保证外网可达，所以不引 marked.js，自己写一个够用的：
 *   围栏代码块 / 标题 / 分隔线 / 引用 / 有序无序嵌套列表 / 表格 /
 *   链接 / 图片 / 加粗 / 斜体 / 删除线 / 行内代码 / 自动链接
 * 流式安全：未闭合的代码围栏、未闭合的加粗、没写完的表格都按"半截"渲染，
 * 下一个 chunk 到达时整体重渲染，最终收敛。
 * 暴露 window.renderMarkdown(text) -> HTML 字符串。内容全部先转义再排版。
 * ============================================================ */
"use strict";

(function () {
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /* ---------------- 行内 ---------------- */
  // 顺序：行内代码先抽出占位（里面的符号不参与任何排版），
  // 再做 图片 -> 链接 -> 自动链接 -> 删除线 -> 加粗 -> 斜体，最后还原代码。
  function inline(text) {
    const codeSpans = [];
    let t = esc(text);

    // `code` 行内代码（支持反引号串内为空的情况）
    t = t.replace(/`([^`\n]+)`/g, (m, code) => {
      codeSpans.push(`<code>${code}</code>`);
      return `\u0000C${codeSpans.length - 1}\u0000`;
    });

    // 图片 ![alt](src)
    t = t.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g,
      (m, alt, src) => `<img class="md-img" src="${src}" alt="${alt}">`);

    // 链接 [text](href)
    t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g,
      (m, label, href) => `<a href="${href}" target="_blank" rel="noopener">${label}</a>`);

    // 裸 URL 自动链接：前一个字符是 "（href="...") 或 >（刚生成的锚文本）就跳过，
    // 避免把已替换好的 <a> 里的 URL 再套一层锚
    t = t.replace(/(^|[^">])(https?:\/\/[^\s<>"']+)/g, (m, pre, url) =>
      `${pre}<a href="${url}" target="_blank" rel="noopener">${url}</a>`);

    // 删除线 ~~x~~（先于加粗，避免 ~~**x**~~ 里星号先被吃掉）
    t = t.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");

    // 加粗 **x** / __x__
    t = t.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    t = t.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");

    // 斜体 *x* / _x_（排除已被加粗消费的；单词内部的下划线不算）
    t = t.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    t = t.replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");

    // 还原行内代码占位
    t = t.replace(/\u0000C(\d+)\u0000/g, (m, i) => codeSpans[Number(i)]);
    return t;
  }

  /* ---------------- 块级 ---------------- */
  function isBlank(line) { return /^\s*$/.test(line); }

  // 标题
  function heading(line) {
    const m = /^(#{1,6})\s+(.*)$/.exec(line);
    if (!m) return null;
    const level = m[1].length;
    return `<h${level}>${inline(m[2])}</h${level}>`;
  }

  // 分隔线
  function hr(line) {
    return /^(\s*)(-{3,}|\*{3,}|_{3,})\s*$/.test(line) ? "<hr>" : null;
  }

  // 引用：连续以 > 开头的行
  function blockquote(lines, i) {
    const buf = [];
    while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
      buf.push(lines[i].replace(/^\s*>\s?/, ""));
      i++;
    }
    return { html: `<blockquote>${renderBlocks(buf)}</blockquote>`, next: i };
  }

  // 列表：支持 - / * / + / 1. 以及按缩进嵌套（每 2 空格一级）
  function listBlock(lines, i) {
    const itemRe = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
    const first = itemRe.exec(lines[i]);
    if (!first) return null;
    const isOrdered = /\d/.test(first[2]);
    const items = [];      // {indent, marker, text}
    while (i < lines.length) {
      const m = itemRe.exec(lines[i]);
      if (m) { items.push({ indent: m[1].replace(/\t/g, "  ").length, marker: m[2], text: m[3] }); i++; }
      // 空行一律终止列表："- 一\n\n1. 甲" 是两段独立列表，不是"跨空行的续表"
      else if (isBlank(lines[i])) break;
      else if (/^\s{2,}\S/.test(lines[i])) {
        // 续行：挂到上一个 item 的文本上
        if (items.length) items[items.length - 1].text += " " + lines[i].trim();
        i++;
      } else break;
    }
    const build = (start, end, indent) => {
      const tag = isOrdered ? "ol" : "ul";
      let html = `<${tag}>`;
      let k = start;
      while (k < end) {
        const it = items[k];
        // 收集本 item 的子列表（缩进更深）
        let childEnd = k + 1;
        while (childEnd < end && items[childEnd].indent > indent) childEnd++;
        html += `<li>${inline(it.text)}`;
        if (childEnd > k + 1) html += build(k + 1, childEnd, items[k + 1].indent);
        html += "</li>";
        k = childEnd;
      }
      return html + `</${tag}>`;
    };
    const baseIndent = items[0].indent;
    return { html: build(0, items.length, baseIndent), next: i };
  }

  // 表格：| a | b | 下一行必须是 |---|---|
  function tableBlock(lines, i) {
    if (!/\|/.test(lines[i])) return null;
    if (i + 1 >= lines.length) return null;
    const sep = lines[i + 1];
    if (!/^\s*\|?[\s:|-]+\|?\s*$/.test(sep) || !/-{2,}/.test(sep)) return null;
    const splitRow = (row) => row.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
    const head = splitRow(lines[i]);
    const body = [];
    let k = i + 2;
    while (k < lines.length && /\|/.test(lines[k]) && !isBlank(lines[k])) { body.push(splitRow(lines[k])); k++; }
    let html = '<table class="md-table"><thead><tr>';
    for (const c of head) html += `<th>${inline(c)}</th>`;
    html += "</tr></thead><tbody>";
    for (const row of body) {
      html += "<tr>";
      for (let c = 0; c < head.length; c++) html += `<td>${inline(row[c] || "")}</td>`;
      html += "</tr>";
    }
    html += "</tbody></table>";
    return { html, next: k };
  }

  function renderBlocks(lines) {
    let html = "";
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (isBlank(line)) { i++; continue; }

      const h = heading(line);
      if (h) { html += h; i++; continue; }

      const hrHtml = hr(line);
      if (hrHtml) { html += hrHtml; i++; continue; }

      if (/^\s*>/.test(line)) {
        const bq = blockquote(lines, i);
        html += bq.html; i = bq.next; continue;
      }

      if (/^(\s*)([-*+]|\d+[.)])\s+/.test(line)) {
        const lb = listBlock(lines, i);
        html += lb.html; i = lb.next; continue;
      }

      if (/\|/.test(line)) {
        const tb = tableBlock(lines, i);
        if (tb) { html += tb.html; i = tb.next; continue; }
      }

      // 段落：收连续的非空非结构行，行内换行按 <br> 处理
      const buf = [line];
      i++;
      while (i < lines.length && !isBlank(lines[i])
             && !/^(#{1,6})\s/.test(lines[i])
             && !/^(\s*)(-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i])
             && !/^\s*>/.test(lines[i])
             && !/^(\s*)([-*+]|\d+[.)])\s+/.test(lines[i])
             && !(i + 1 < lines.length && /\|/.test(lines[i]) && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && /-{2,}/.test(lines[i + 1]))) {
        buf.push(lines[i]);
        i++;
      }
      html += `<p>${buf.map(inline).join("<br>")}</p>`;
    }
    return html;
  }

  /* ---------------- 入口 ---------------- */
  function renderMarkdown(text) {
    if (text == null) return "";
    const src = String(text);
    // 先把围栏代码块整体抠出来（未闭合的围栏收到文末）。
    // CommonMark 允许围栏前最多 3 个空格缩进。
    const fenceRe = /(^|\n)[ ]{0,3}(`{3,}|~{3,})[ \t]*([\w+-]*)[ \t]*(?:\n|$)/;
    const segments = [];   // {type:"code"|"text", lang, content}
    let rest = src;
    for (;;) {
      const m = fenceRe.exec(rest);
      if (!m) { segments.push({ type: "text", content: rest }); break; }
      if (m.index > 0 || m[1]) segments.push({ type: "text", content: rest.slice(0, m.index + m[1].length) });
      const fence = m[2];
      const lang = m[3] || "";
      // 闭合围栏与开栏同符同长（允许前导缩进）
      const closeRe = new RegExp("\\n[ ]{0,3}" + fence.replace(/`/g, "\\`") + "[ \\t]*(?=\\n|$)");
      const cm = closeRe.exec(rest.slice(m.index + m[0].length));
      const bodyStart = m.index + m[0].length;
      if (cm) {
        segments.push({ type: "code", lang, content: rest.slice(bodyStart, bodyStart + cm.index) });
        rest = rest.slice(bodyStart + cm.index + cm[0].length);
      } else {
        // 未闭合：流式中的半截代码块，渲染到文末
        segments.push({ type: "code", lang, content: rest.slice(bodyStart) });
        rest = "";
      }
    }

    let html = "";
    for (const seg of segments) {
      if (seg.type === "code") {
        const langTag = seg.lang ? `<div class="md-code-lang">${esc(seg.lang)}</div>` : "";
        html += `<div class="md-code-block">${langTag}<pre><code>${esc(seg.content.replace(/\n$/, ""))}</code></pre></div>`;
      } else {
        html += renderBlocks(seg.content.split(/\r?\n/));
      }
    }
    return html;
  }

  window.renderMarkdown = renderMarkdown;
  window.mdEscape = esc;
})();

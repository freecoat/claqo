// Claqo — renderer Markdown sicuro per le risposte dell'assistente (α.172.349).
// Escape prima di tutto, poi blocchi (titoli, elenchi anche annidati, tabelle,
// citazioni, codice, separatori) e inline (grassetto, corsivo, barrato,
// codice, link). Link ammessi: percorsi interni "/..." e http(s).
(function (root) {
  "use strict";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function safeHref(u) {
    u = (u || "").trim();
    if (/^\/(?!\/)/.test(u)) return { href: u, ext: false };
    if (/^https?:\/\//i.test(u)) return { href: u, ext: true };
    return null;
  }

  // Inline su testo NON ancora escapato.
  // Caratteri di controllo tolti in ingresso: \u0000/\u0001 sono i segnaposto
  // interni di codice e link e non devono poter arrivare dal testo.
  var CTRL_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;

  function inline(text) {
    var codes = [];
    var s = String(text).replace(CTRL_RE, "").replace(/`([^`\n]+)`/g, function (_, c) {
      codes.push("<code>" + esc(c) + "</code>");
      return "\u0000" + (codes.length - 1) + "\u0000";
    });
    var links = [];
    s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (all, label, url) {
      var h = safeHref(url);
      if (!h) return all;
      links.push('<a href="' + esc(h.href) + '"' + (h.ext ? ' target="_blank" rel="noopener noreferrer"' : "") +
                 ">" + esc(label) + "</a>");
      return "\u0001" + (links.length - 1) + "\u0001";
    });
    s = esc(s);
    s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)"\u0000-\u001F]+[^\s<).,;:!?"\u0000-\u001F])/g, function (_, pre, url) {
      return pre + '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + url + "</a>";
    });
    s = s.replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^_\n]+?)__/g, "<strong>$1</strong>");
    s = s.replace(/~~([^~\n]+?)~~/g, "<del>$1</del>");
    s = s.replace(/(^|[^\w*])\*([^*\s][^*\n]*?)\*(?!\w)/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^\w])_([^_\s][^_\n]*?)_(?!\w)/g, "$1<em>$2</em>");
    s = s.replace(/\u0001(\d+)\u0001/g, function (_, i) { return links[+i]; });
    s = s.replace(/\u0000(\d+)\u0000/g, function (_, i) { return codes[+i]; });
    return s;
  }

  function splitRow(line) {
    var t = line.trim();
    if (t.charAt(0) === "|") t = t.slice(1);
    if (t.charAt(t.length - 1) === "|") t = t.slice(0, -1);
    return t.split("|").map(function (c) { return c.trim(); });
  }
  var SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
  var LIST_RE = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;

  function renderTable(lines) {
    var head = splitRow(lines[0]);
    var aligns = splitRow(lines[1]).map(function (c) {
      var l = c.charAt(0) === ":", r = c.charAt(c.length - 1) === ":";
      return r && !l ? "right" : (l && r ? "center" : "");
    });
    var h = ['<div class="md-table"><table><thead><tr>'];
    head.forEach(function (c, i) {
      h.push("<th" + (aligns[i] ? ' style="text-align:' + aligns[i] + '"' : "") + ">" + inline(c) + "</th>");
    });
    h.push("</tr></thead><tbody>");
    lines.slice(2).forEach(function (ln) {
      var cells = splitRow(ln);
      h.push("<tr>");
      for (var i = 0; i < head.length; i++) {
        h.push("<td" + (aligns[i] ? ' style="text-align:' + aligns[i] + '"' : "") + ">" + inline(cells[i] || "") + "</td>");
      }
      h.push("</tr>");
    });
    h.push("</tbody></table></div>");
    return h.join("");
  }

  function renderList(lines) {
    // Pila di livelli per indentazione: {indent, tag}
    var out = [], stack = [];
    lines.forEach(function (ln) {
      var m = ln.match(LIST_RE);
      if (!m) {   // riga di continuazione dell'ultimo punto
        if (out.length) out[out.length - 1] = out[out.length - 1].replace(/<\/li>$/, "<br>" + inline(ln.trim()) + "</li>");
        return;
      }
      var indent = m[1].replace(/\t/g, "  ").length;
      var tag = /\d/.test(m[2]) ? "ol" : "ul";
      while (stack.length && indent < stack[stack.length - 1].indent) {
        out.push("</" + stack.pop().tag + ">");
        if (out.length > 1) out.push("</li>");
      }
      var top = stack[stack.length - 1];
      if (top && indent === top.indent && top.tag !== tag) {   // da puntato a numerato
        out.push("</" + stack.pop().tag + ">");
        top = stack[stack.length - 1];
      }
      if (!top || indent > top.indent) {
        if (top && out.length) out[out.length - 1] = out[out.length - 1].replace(/<\/li>$/, "");
        var start = tag === "ol" && parseInt(m[2], 10) > 1 ? ' start="' + parseInt(m[2], 10) + '"' : "";
        out.push("<" + tag + start + ">");
        stack.push({ indent: indent, tag: tag });
      }
      out.push("<li>" + inline(m[3]) + "</li>");
    });
    while (stack.length) {
      out.push("</" + stack.pop().tag + ">");
      if (stack.length) out.push("</li>");
    }
    return out.join("");
  }

  function renderBlocks(text) {
    var lines = text.split("\n"), out = [], i = 0, para = [];
    function flush() {
      if (para.length) { out.push("<p>" + para.map(inline).join("<br>") + "</p>"); para = []; }
    }
    while (i < lines.length) {
      var ln = lines[i], t = ln.trim(), m;
      if (!t) { flush(); i++; continue; }
      if ((m = t.match(/^(#{1,6})\s+(.*)$/))) {
        flush();
        var lvl = Math.min(6, m[1].length + 2);   // # → h3: il pannello non ha bisogno di h1
        out.push("<h" + lvl + ">" + inline(m[2].replace(/\s+#+$/, "")) + "</h" + lvl + ">");
        i++; continue;
      }
      if (/^([-*_])(\s*\1){2,}$/.test(t)) { flush(); out.push("<hr>"); i++; continue; }
      if (t.indexOf("|") !== -1 && i + 1 < lines.length && SEP_RE.test(lines[i + 1]) && lines[i + 1].indexOf("-") !== -1) {
        flush();
        var tbl = [ln, lines[i + 1]];
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].indexOf("|") !== -1) tbl.push(lines[i++]);
        out.push(renderTable(tbl));
        continue;
      }
      if (t.charAt(0) === ">") {
        flush();
        var q = [];
        while (i < lines.length && lines[i].trim().charAt(0) === ">") q.push(lines[i++].trim().replace(/^>\s?/, ""));
        out.push("<blockquote>" + renderBlocks(q.join("\n")) + "</blockquote>");
        continue;
      }
      if (LIST_RE.test(ln)) {
        flush();
        var items = [];
        while (i < lines.length) {
          var l2 = lines[i];
          if (LIST_RE.test(l2)) { items.push(l2); i++; continue; }
          // continuazione indentata
          if (l2.trim() && /^\s{2,}/.test(l2) && items.length) { items.push(l2); i++; continue; }
          break;
        }
        out.push(renderList(items));
        continue;
      }
      para.push(t);
      i++;
    }
    flush();
    return out.join("");
  }

  function render(text) {
    var src = String(text == null ? "" : text).replace(/\r\n?/g, "\n").replace(CTRL_RE, "");
    var parts = src.split(/^```[^\n]*\n?/m), out = [];
    // indici dispari = blocchi di codice (fence aperto/chiuso)
    for (var i = 0; i < parts.length; i++) {
      if (i % 2) out.push('<pre><code>' + esc(parts[i].replace(/\n$/, "")) + "</code></pre>");
      else if (parts[i].trim()) out.push(renderBlocks(parts[i]));
    }
    return out.join("");
  }

  root.mfRenderMarkdown = render;
  if (typeof module !== "undefined" && module.exports) module.exports = { render: render };
})(typeof window !== "undefined" ? window : globalThis);

// Reads Danske Spil's results page (danskespil.dk/tips/resultater): opens
// every coupon panel shown (Måljagt left out) and returns per coupon its name,
// game, date, pool, prize groups and per match the signs, the tippers' and
// trend shares and the sign that came in. Used by the results bookmark
// (index.html inlines the function) and by the watcher (watch.py evaluates
// this file). `say(text)` reports progress; `limit` stops after that many
// coupons. The function body is written without comments or line-dependent
// syntax: the bookmark makes it one line.
async function n95ReadTipsResults(say, limit) {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const OUT = "[class*=poolsResultEventRowOutcomeName]";
  const heads = [...document.querySelectorAll("[class^=resultedPoolDetails-]")];
  const out = [];
  for (let i = 0; i < heads.length && !(limit && out.length >= limit); i++) {
    const h = heads[i], head = h.innerText.split("\n").map(x => x.trim()).filter(Boolean);
    if (/m.ljagt/i.test(head.join(" "))) continue;
    say("reading " + (i + 1) + " of " + heads.length);
    const box = h.parentElement;
    if (!box.querySelector(OUT)) { h.click(); for (let k = 0; k < 50 && !box.querySelector(OUT); k++) await sleep(150); await sleep(250); }
    const txt = box.innerText.replace(/[  ]/g, " ");
    const pool = (txt.match(/Præmiepulje ([\d.,]+) kr/) || [])[1] || null;
    const prizes = [...txt.matchAll(/^(\d+)\t([\d.]+)\t([\d.,]+) kr/gm)].map(m => [+m[1], +m[2].replace(/\./g, ""), m[3]]);
    const matches = []; let row = null, cur = null;
    for (const n of box.querySelectorAll(OUT)) {
      let col = n.parentElement; while (col && col !== box && !/%/.test(col.innerText)) col = col.parentElement;
      if (!col || col === box) continue;
      if (col.parentElement !== row) { row = col.parentElement; let mr = row; while (mr && mr !== box && !/Andre tippere/.test(mr.innerText)) mr = mr.parentElement;
        const ml = (mr || row).innerText.split("\n").map(x => x.trim()).filter(Boolean);
        const two = ml[2] && !/^Andre tippere$/i.test(ml[2]);
        cur = { home: ml[1] || null, away: two ? ml[2] : null, signs: "", crowd: [], trend: [], win: -1 }; matches.push(cur); }
      const pc = col.innerText.match(/\d+(?=%)/g) || [];
      if (n.className.includes("winPools")) cur.win = cur.signs.length;
      cur.signs += n.textContent.trim().toUpperCase(); cur.crowd.push(pc[0] != null ? +pc[0] : null); cur.trend.push(pc[1] != null ? +pc[1] : null);
    }
    if (matches.length) out.push({ name: head[0] || "", game: head[1] || "", date: head[2] || "", pool, prizes, matches });
  }
  return out;
}

(function (PB) {
  "use strict";
  var $ = PB.$, esc = PB.esc;
  var DEFAULT_VB = PB.DEFAULT_VB, VB_STATE = PB.VB_STATE, VB_RAF = PB.VB_RAF, LAYOUT_CACHE = PB.LAYOUT_CACHE;

  /* =========================================================
   * 5. 真实坐标交互式 SVG 画布与动画引擎
   * ========================================================= */
  function clampNum(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }

  function anchorOnBox(box, tx, ty) {
    var x1 = box.x, y1 = box.y, x2 = box.x + box.w, y2 = box.y + box.h;
    var padX = Math.min(6, box.w * 0.2);
    var padY = Math.min(4, box.h * 0.2);
    if (tx < x1) return { x: x1, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "L" };
    if (tx > x2) return { x: x2, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "R" };
    if (ty < y1) return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y1, side: "T" };
    if (ty > y2) return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y2, side: "B" };
    var dL = Math.abs(tx - x1), dR = Math.abs(x2 - tx), dT = Math.abs(ty - y1), dB = Math.abs(y2 - ty);
    var m = Math.min(dL, dR, dT, dB);
    if (m === dL) return { x: x1, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "L" };
    if (m === dR) return { x: x2, y: +clampNum(ty, y1 + padY, y2 - padY).toFixed(1), side: "R" };
    if (m === dT) return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y1, side: "T" };
    return { x: +clampNum(tx, x1 + padX, x2 - padX).toFixed(1), y: y2, side: "B" };
  }

  function facingAnchors(b1, b2, fyHint, tyHint) {
    var cx1 = b1.x + b1.w / 2, cy1 = b1.y + b1.h / 2;
    var cx2 = b2.x + b2.w / 2, cy2 = b2.y + b2.h / 2;
    var padY1 = Math.min(6, b1.h * 0.22), padY2 = Math.min(6, b2.h * 0.22);
    var padX1 = Math.min(8, b1.w * 0.22), padX2 = Math.min(8, b2.w * 0.22);
    if (b2.x > b1.x + b1.w + 4) {
      return {
        axis: "H",
        a1: { x: +(b1.x + b1.w).toFixed(1), y: +clampNum(fyHint !== null ? fyHint : cy1, b1.y + padY1, b1.y + b1.h - padY1).toFixed(1) },
        a2: { x: +b2.x.toFixed(1), y: +clampNum(tyHint !== null ? tyHint : cy2, b2.y + padY2, b2.y + b2.h - padY2).toFixed(1) }
      };
    }
    if (b1.x > b2.x + b2.w + 4) {
      return {
        axis: "H",
        a1: { x: +b1.x.toFixed(1), y: +clampNum(fyHint !== null ? fyHint : cy1, b1.y + padY1, b1.y + b1.h - padY1).toFixed(1) },
        a2: { x: +(b2.x + b2.w).toFixed(1), y: +clampNum(tyHint !== null ? tyHint : cy2, b2.y + padY2, b2.y + b2.h - padY2).toFixed(1) }
      };
    }
    if (cy2 >= cy1) {
      return {
        axis: "V",
        a1: { x: +clampNum(cx1, b1.x + padX1, b1.x + b1.w - padX1).toFixed(1), y: +(b1.y + b1.h).toFixed(1) },
        a2: { x: +clampNum(cx2, b2.x + padX2, b2.x + b2.w - padX2).toFixed(1), y: +b2.y.toFixed(1) }
      };
    }
    return {
      axis: "V",
      a1: { x: +clampNum(cx1, b1.x + padX1, b1.x + b1.w - padX1).toFixed(1), y: +b1.y.toFixed(1) },
      a2: { x: +clampNum(cx2, b2.x + padX2, b2.x + b2.w - padX2).toFixed(1), y: +(b2.y + b2.h).toFixed(1) }
    };
  }

  function buildBoardGeometry(preview, tones) {
    tones = tones || {};
    var comps = (preview && preview.components) || [];
    var wires = (preview && preview.wires) || [];
    var netLinks = (preview && preview.net_links) || [];
    var bounds = (preview && preview.bounds) || { min_x: 0, max_x: 100, min_y: 0, max_y: 100 };
    var isDense = comps.length > 24;
    var isMidSmall = comps.length > 10 && comps.length <= 24;

    var minX = bounds.min_x, maxX = bounds.max_x;
    var minY = bounds.min_y, maxY = bounds.max_y;
    var spanX = Math.max(20, maxX - minX);
    var spanY = Math.max(20, maxY - minY);

    var padL = isMidSmall ? 36 : 42;
    var padR = isMidSmall ? 36 : 42;
    var padT = isMidSmall ? 20 : 30;
    var padB = isMidSmall ? 26 : 34;
    var drawW = 560 - padL - padR;
    var drawH = 220 - padT - padB;
    var scaleY = Math.min(drawW / spanX, drawH / spanY);
    var scaleX = isMidSmall ? Math.min(drawW / spanX, (drawH / spanY) * 1.85) : scaleY;
    if (isMidSmall) scaleY = drawH / spanY;
    var offX = padL + (drawW - spanX * scaleX) / 2;
    var offY = padT + (drawH - spanY * scaleY) / 2;

    function mapX(x) { return +(offX + (x - minX) * scaleX).toFixed(1); }
    function mapY(y) { return +(offY + (maxY - y) * scaleY).toFixed(1); }

    var midBoxW = 28, midBoxH = 13.5;
    if (isMidSmall) {
      var nonMcuPts = comps.filter(function (c) { return !c.is_mcu && c.designator; }).map(function (c) {
        return { x: mapX(c.x), y: mapY(c.y) };
      });
      var minDx = 999, minDy = 999;
      for (var i = 0; i < nonMcuPts.length; i++) {
        for (var j = i + 1; j < nonMcuPts.length; j++) {
          var dx = Math.abs(nonMcuPts[i].x - nonMcuPts[j].x);
          var dy = Math.abs(nonMcuPts[i].y - nonMcuPts[j].y);
          if (dy < 12 && dx > 1 && dx < minDx) minDx = dx;
          if (dx < 24 && dy > 1 && dy < minDy) minDy = dy;
        }
      }
      midBoxW = +clampNum(Math.min(28, minDx - 4), 22, 28).toFixed(1);
      midBoxH = +clampNum(Math.min(13.5, minDy - 2.6), 11, 13.5).toFixed(1);
    }

    var boxes = {};
    var compNodes = [];
    comps.forEach(function (c) {
      var des = c.designator;
      if (!des) return;
      var cx = mapX(c.x);
      var cy = mapY(c.y);
      var w = c.is_mcu ? 72 : 34;
      var h = c.is_mcu ? 44 : 20;

      if (isMidSmall) {
        if (c.is_mcu && c.pin_bounds) {
          var mpb = c.pin_bounds;
          var mpx1 = mapX(mpb.min_x), mpx2 = mapX(mpb.max_x);
          var mpy1 = mapY(mpb.max_y), mpy2 = mapY(mpb.min_y);
          var mPinW = Math.max(0, mpx2 - mpx1);
          var mPinH = Math.max(0, mpy2 - mpy1);
          w = Math.round(clampNum(mPinW > 24 ? mPinW - 14 : 52, 46, 62));
          h = Math.round(clampNum(mPinH - 10, 56, 118));
          cx = +((mpx1 + mpx2) / 2).toFixed(1);
          cy = +((mpy1 + mpy2) / 2).toFixed(1);
        } else if (c.is_mcu) {
          w = 54;
          h = 56;
        } else {
          w = midBoxW;
          h = midBoxH;
        }
      } else if (!isDense && c.pin_bounds) {
        var pb = c.pin_bounds;
        var px1 = mapX(pb.min_x), px2 = mapX(pb.max_x);
        var py1 = mapY(pb.max_y), py2 = mapY(pb.min_y);
        var pinW = Math.max(0, px2 - px1);
        var pinH = Math.max(0, py2 - py1);
        var pcx = (px1 + px2) / 2;
        var pcy = (py1 + py2) / 2;
        if (c.is_mcu) {
          w = Math.round(clampNum(pinW > 30 ? pinW - 22 : 84, 76, 104));
          h = Math.round(clampNum(pinH + 18, 52, 94));
          cx = +pcx.toFixed(1);
          cy = +pcy.toFixed(1);
        } else {
          w = Math.round(clampNum(des.length * 7 + 12, 40, 54));
          h = Math.round(clampNum(pinH > 12 ? pinH + 14 : 22, 22, 54));
          if (pinH > 0) cy = +pcy.toFixed(1);
        }
      }

      var x = +clampNum(cx - w / 2, 18, 542 - w).toFixed(1);
      var y = +clampNum(cy - h / 2, 16, 194 - h).toFixed(1);
      boxes[des] = { x: x, y: y, w: w, h: h };
      compNodes.push({ c: c, x: x, y: y, w: w, h: h, compact: isMidSmall });
    });

    var pinDots = [];
    var wirePaths = wires.slice(0, 260).map(function (w) {
      var wx1 = mapX(w.x1), wy1 = mapY(w.y1);
      var wx2 = mapX(w.x2), wy2 = mapY(w.y2);
      var fromPart = w.from_part || "";
      var toPart = w.to_part || "";
      var hasBothEnds = !!(fromPart && toPart && fromPart !== toPart);
      var isStub = isMidSmall && !hasBothEnds;
      var pts = [[wx1, wy1], [wx2, wy2]];
      if (!isDense) {
        if (fromPart && boxes[fromPart]) {
          var a1 = anchorOnBox(boxes[fromPart], wx1, wy1);
          if (Math.abs(a1.x - wx1) > 0.6 || Math.abs(a1.y - wy1) > 0.6) {
            pts.unshift([a1.x, a1.y]);
          }
          if (!isStub) pinDots.push({ x: a1.x, y: a1.y, parts: [fromPart, toPart], net: false, compact: isMidSmall });
        }
        if (toPart && boxes[toPart]) {
          var a2 = anchorOnBox(boxes[toPart], wx2, wy2);
          if (Math.abs(a2.x - wx2) > 0.6 || Math.abs(a2.y - wy2) > 0.6) {
            pts.push([a2.x, a2.y]);
          }
          if (!isStub) pinDots.push({ x: a2.x, y: a2.y, parts: [fromPart, toPart], net: false, compact: isMidSmall });
        }
      }
      return {
        pts: pts,
        fromPart: fromPart,
        toPart: toPart,
        isPower: !!w.is_power,
        isNetLink: false,
        isStub: isStub,
        dense: isDense
      };
    });

    var netPaths = [];
    if (!isDense && netLinks.length) {
      var pairCount = {};
      netLinks.slice(0, 48).forEach(function (lk) {
        var b1 = boxes[lk.from_part], b2 = boxes[lk.to_part];
        if (!b1 || !b2) return;
        var pk = [lk.from_part, lk.to_part].sort().join("|");
        var idx = pairCount[pk] || 0;
        pairCount[pk] = idx + 1;
        var fyHint = lk.from_y !== undefined ? mapY(lk.from_y) : null;
        var tyHint = lk.to_y !== undefined ? mapY(lk.to_y) : null;
        var fa = facingAnchors(b1, b2, fyHint, tyHint);
        var pts;
        if (fa.axis === "H") {
          var frac = clampNum(0.38 + (idx % 4) * 0.12, 0.25, 0.78);
          var midX = +(fa.a1.x + (fa.a2.x - fa.a1.x) * frac).toFixed(1);
          pts = [[fa.a1.x, fa.a1.y], [midX, fa.a1.y], [midX, fa.a2.y], [fa.a2.x, fa.a2.y]];
        } else {
          var fracY = clampNum(0.38 + (idx % 4) * 0.12, 0.25, 0.78);
          var midY = +(fa.a1.y + (fa.a2.y - fa.a1.y) * fracY).toFixed(1);
          pts = [[fa.a1.x, fa.a1.y], [fa.a1.x, midY], [fa.a2.x, midY], [fa.a2.x, fa.a2.y]];
        }
        pinDots.push({ x: fa.a1.x, y: fa.a1.y, parts: [lk.from_part, lk.to_part], net: true, compact: isMidSmall });
        pinDots.push({ x: fa.a2.x, y: fa.a2.y, parts: [lk.from_part, lk.to_part], net: true, compact: isMidSmall });
        netPaths.push({
          pts: pts,
          fromPart: lk.from_part,
          toPart: lk.to_part,
          isPower: !!lk.is_power,
          isNetLink: true,
          isStub: false,
          dense: false
        });
      });
    }

    return { boxes: boxes, compNodes: compNodes, wirePaths: wirePaths, netPaths: netPaths, pinDots: pinDots };
  }

  function focusBoxForRect(b) {
    if (!b) return DEFAULT_VB.slice();
    var pad = 42;
    var w = b.w + pad * 2;
    var h = b.h + pad * 2;
    var ratio = 560 / 220;
    if (w / h > ratio) h = w / ratio;
    else w = h * ratio;
    var minW = Math.round(560 / 1.85);
    if (w < minW) { w = minW; h = w / ratio; }
    var cx = b.x + b.w / 2, cy = b.y + b.h / 2;
    var x = Math.max(0, Math.min(560 - w, cx - w / 2));
    var y = Math.max(0, Math.min(220 - h, cy - h / 2));
    return [x, y, w, h];
  }

  function animateViewBox(svgId, targetBox, resetBtnId) {
    var svg = $(svgId);
    if (!svg) return;
    if (VB_RAF[svgId]) { cancelAnimationFrame(VB_RAF[svgId]); VB_RAF[svgId] = null; }
    var from = (VB_STATE[svgId] || DEFAULT_VB).slice();
    var to = targetBox.slice();
    var isZoomed = Math.abs(to[2] - DEFAULT_VB[2]) > 4;
    var rbtn = resetBtnId ? $(resetBtnId) : null;
    if (rbtn) rbtn.classList.toggle("hidden", !isZoomed);

    if (PB.reduceMotion()) {
      VB_STATE[svgId] = to;
      svg.setAttribute("viewBox", to.map(function (n) { return n.toFixed(1); }).join(" "));
      return;
    }
    var start = performance.now(), dur = 420;
    function step(now) {
      var t = Math.min(1, (now - start) / dur);
      var k = 1 - Math.pow(1 - t, 3);
      var cur = [
        from[0] + (to[0] - from[0]) * k,
        from[1] + (to[1] - from[1]) * k,
        from[2] + (to[2] - from[2]) * k,
        from[3] + (to[3] - from[3]) * k
      ];
      VB_STATE[svgId] = cur;
      svg.setAttribute("viewBox", cur.map(function (n) { return n.toFixed(2); }).join(" "));
      if (t < 1) VB_RAF[svgId] = requestAnimationFrame(step);
      else VB_RAF[svgId] = null;
    }
    VB_RAF[svgId] = requestAnimationFrame(step);
  }

  function renderBoardSvg(preview, tones, caption, svgId, focusPart, neutralMcu) {
    var geom = buildBoardGeometry(preview, tones);
    LAYOUT_CACHE[svgId] = geom.boxes;
    var curVb = (VB_STATE[svgId] || DEFAULT_VB).map(function (n) { return n.toFixed(2); }).join(" ");
    var focusTone = focusPart ? (tones[focusPart] || "warn") : "";

    function wireHtml(w) {
      var isHl = !!(focusPart && (w.fromPart === focusPart || w.toPart === focusPart));
      var cls = "cv-wire" +
        (w.dense ? " dense" : "") +
        (w.isStub ? " stub" : "") +
        (w.isNetLink ? " cv-wire-net" : "") +
        (w.isPower ? " power" : "") +
        (isHl ? " hl " + focusTone : "");
      var ptsStr = w.pts.map(function (p) { return p[0] + "," + p[1]; }).join(" ");
      return '<polyline class="' + cls + '" points="' + ptsStr + '"/>';
    }

    var netWiresHtml = geom.netPaths.map(wireHtml).join("");
    var wiresHtml = geom.wirePaths.map(wireHtml).join("");

    var dotsHtml = "";
    if (geom.pinDots.length) {
      var seenDot = {};
      dotsHtml = geom.pinDots.map(function (d) {
        var key = d.x + "," + d.y + "," + (d.net ? "n" : "w");
        if (seenDot[key]) return "";
        seenDot[key] = true;
        var isHl = !!(focusPart && d.parts.indexOf(focusPart) >= 0);
        var cls = "cv-pin-dot" + (d.net ? " net" : "") + (isHl ? " hl " + focusTone : "");
        var r = isHl ? (d.compact ? "1.8" : "2.4") : (d.compact ? "1.3" : "1.9");
        return '<circle class="' + cls + '" cx="' + d.x + '" cy="' + d.y + '" r="' + r + '"/>';
      }).join("");
    }

    var partsHtml = geom.compNodes.map(function (item) {
      var c = item.c;
      var t = tones[c.designator];
      if (!t && c.is_mcu && !neutralMcu) t = "ok";
      var pCls = "cv-part" + (t ? " hl " + t : "");
      var tCls = "cv-t" + (item.compact && !c.is_mcu ? " sm" : "") + (t ? " hl " + t : "");
      return '<g class="cv-node" data-part="' + esc(c.designator) + '">' +
        '<rect class="' + pCls + '" x="' + item.x + '" y="' + item.y + '" width="' + item.w + '" height="' + item.h + '" rx="' + (item.compact && !c.is_mcu ? "3.5" : "5") + '"/>' +
        '<text class="' + tCls + '" x="' + (item.x + item.w / 2) + '" y="' + (item.y + item.h / 2 + (c.is_mcu ? -2 : (item.compact ? 2.5 : 3))) + '">' + esc(c.designator) + "</text>" +
        (c.is_mcu ? '<text class="cv-s" x="' + (item.x + item.w / 2) + '" y="' + (item.y + item.h / 2 + 11) + '">MCU</text>' : "") +
        "</g>";
    }).join("");

    var fx = "";
    if (focusPart && geom.boxes[focusPart]) {
      var fb = geom.boxes[focusPart];
      var ft = tones[focusPart] || "warn";
      var x = fb.x - 5, y = fb.y - 5, w = fb.w + 10, h = fb.h + 10, s = 7;
      var d = "M" + x + " " + (y + s) + " V" + y + " H" + (x + s) +
        " M" + (x + w - s) + " " + y + " H" + (x + w) + " V" + (y + s) +
        " M" + (x + w) + " " + (y + h - s) + " V" + (y + h) + " H" + (x + w - s) +
        " M" + (x + s) + " " + (y + h) + " H" + x + " V" + (y + h - s);
      fx = '<rect class="cv-pulse ' + ft + '" x="' + (fb.x - 3) + '" y="' + (fb.y - 3) + '" width="' + (fb.w + 6) + '" height="' + (fb.h + 6) + '" rx="7"/>' +
        '<path class="cv-reticle ' + ft + '" d="' + d + '"/>';
    }

    var holes = [[24, 24], [536, 24], [24, 196], [536, 196]].map(function (h) {
      return '<circle class="cv-hole" cx="' + h[0] + '" cy="' + h[1] + '" r="6"/>';
    }).join("");

    return '<svg id="' + svgId + '" viewBox="' + curVb + '" role="img" aria-label="工程真实器件定位预览">' +
      '<rect class="cv-board" x="8" y="8" width="544" height="204" rx="14"/>' +
      holes + netWiresHtml + wiresHtml + partsHtml + dotsHtml + fx +
      '<text class="cv-s" x="280" y="207">' + esc(caption) + "</text>" +
      "</svg>";
  }

  PB.focusBoxForRect = focusBoxForRect;
  PB.animateViewBox = animateViewBox;
  PB.renderBoardSvg = renderBoardSvg;
})((typeof window !== "undefined" ? window : globalThis).PinBridgeUI);

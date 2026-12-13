// tests/frontend/GUIDE.js —— 由 devtools/frontend_slice.py --run GUIDE 执行。
// 断多页向导那四条"任务作者写在 flow 里、前端照着解释"的规则（B4 批次⑩ 拆出来）。
// 这些规则解释错了页面不报错，只会安静地把图配错字段、把该填的藏起来。
const __fails = [];
function eq(got, want, why) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
  }
}

// ── 引导图 URL：两段都得转义（图名来自任务作者，会话 id 来自服务端）──
eq(guideImageSrc("S1", "a.png"), "/guide_img/S1/a.png", "基本形状");
eq(guideImageSrc("S 1", "b c.png"), "/guide_img/S%201/b%20c.png", "空格不许把路径劈成两段");
eq(guideImageSrc("S1", "../secret.png"), "/guide_img/S1/..%2Fsecret.png",
   "图名里的 / 必须转义，不许拼成跨目录的 URL");
eq(guideImageSrc(undefined, undefined), "/guide_img//", "缺参数也不许炸（顶多是张坏图）");

// ── 类型选择器：每组未选时默认 type1 ─────────────────────────
const fields = [
  { key: "t1", group_toggle: "side", default: "fore" },
  { key: "t2", group_toggle: "stern" },                 // 没写 default
  { key: "x", label: "普通字段" },                       // 不是选择器
];
eq(guideToggleDefaults(fields), { side: "fore", stern: "type1" }, "选择器进表、普通字段不进");
eq(guideToggleDefaults([]), {}, "没有选择器就是空表");
eq(guideToggleDefaults(undefined), {}, "字段表缺失也不许炸");
eq(guideToggleDefaults([null, { group_toggle: "g" }]), { g: "type1" }, "脏条目跳过");

// ── 映射分组：下标要留住（后面按它回原表取值）────────────────
const map = [
  { image: "a.png", type_group: "side", type_value: "fore" },
  { image: "b.png" },
  { image: "c.png", type_group: "side", type_value: "aft" },
  { image: "d.png", type_group: "stern", type_value: "fore" },
];
const g = groupGuideMappings(map);
eq(g.typeGroups.side, [0, 2], "同组按出现顺序记下标");
eq(g.typeGroups.stern, [3], "另一组各记各的");
eq(g.regularMappings, [1], "没分组的照直渲染");
eq(groupGuideMappings([]).regularMappings, [], "空映射");
eq(groupGuideMappings(undefined).typeGroups, {}, "没写 image_fields_map 也不许炸");
eq(groupGuideMappings([null, { image: "x" }]).regularMappings, [0, 1],
   "脏条目按普通行处理，不整个函数崩掉");

// ── 行的显隐：没分组的一直显示，分了组的要命中当前选择 ────────
const fore = { type_group: "side", type_value: "fore" };
const aft = { type_group: "side", type_value: "aft" };
eq(guideRowVisible({ image: "plain.png" }, {}), true, "没分组的一直显示");
eq(guideRowVisible(fore, { side: "fore" }), true, "选中 fore：fore 行显示");
eq(guideRowVisible(aft, { side: "fore" }), false, "选中 fore：aft 行藏起来");
eq(guideRowVisible({ type_group: "side", type_value: "type1" }, {}), true,
   "选择表空 → 按默认档 type1 算，type1 的行显示");
eq(guideRowVisible(aft, {}), false, "选择表空时非默认档的行仍然藏着");
eq(guideRowVisible({ type_group: "side", type_value: "type1" }, { side: "aft" }), false,
   "默认档被改走之后，默认档的行要藏起来");
eq(guideRowVisible(null, {}), true, "mapping 缺失不许炸");

// Node node:test 纯逻辑测试：表单 schema/显隐/合并/校验 与 右侧 workflow 分组规则。
import test from "node:test";
import assert from "node:assert/strict";

import {
  iterFields, fieldLabels, fieldVisible, defaultValues,
  mergeDraftValues, validateClientForm,
} from "../../host/static/js/core/forms.js";
import {
  groupRailItems, historyOutcome, normalizeRailItem,
} from "../../host/static/js/core/workflow.js";

const SCHEMA = {
  title: "示例",
  layout: "flat",
  pages: [
    {
      title: "第一页",
      fields: [
        { key: "mode", label: "模式", type: "select", default: "a", options: [{ value: "a", label: "甲" }, { value: "b", label: "乙" }] },
        { key: "count", label: "数量", type: "number", default: 2, min: 1, max: 10, required: true },
      ],
    },
    {
      title: "第二页",
      sections: [{
        title: "条件区",
        fields: [
          { key: "extra", label: "乙专属参数", type: "text", required: true, visible_when: { key: "mode", equals: "b" } },
          { key: "pick", label: "多选", type: "multi_select", default: [], options: [{ value: "x", label: "X" }, { value: "y", label: "Y" }] },
        ],
      }],
    },
  ],
};

test("iterFields 覆盖 pages 内 fields 与 sections.fields，fieldLabels 正确", () => {
  const all = iterFields(SCHEMA);
  assert.equal(all.length, 4);
  assert.deepEqual(all.map((f) => f.key), ["mode", "count", "extra", "pick"]);
  const labels = fieldLabels(SCHEMA);
  assert.equal(labels.count, "数量");
  assert.equal(labels.extra, "乙专属参数");
});

test("fieldVisible 支持 equals 与 in，缺省恒真", () => {
  assert.equal(fieldVisible({ key: "a", type: "text" }, {}), true);
  assert.equal(fieldVisible({ visible_when: { key: "mode", equals: "b" } }, { mode: "b" }), true);
  assert.equal(fieldVisible({ visible_when: { key: "mode", equals: "b" } }, { mode: "a" }), false);
  assert.equal(fieldVisible({ visible_when: { key: "mode", in: ["a", "b"] } }, { mode: "a" }), true);
  assert.equal(fieldVisible({ visible_when: { key: "mode", in: ["b"] } }, { mode: "a" }), false);
});

test("validateClientForm：可见字段必填/范围/选项校验，隐藏必填豁免", () => {
  const okA = validateClientForm(SCHEMA, { mode: "a", count: 3, pick: ["x"] });
  assert.equal(okA.ok, true, JSON.stringify(okA.errors));
  const badRange = validateClientForm(SCHEMA, { mode: "a", count: 99 });
  assert.equal(badRange.ok, false);
  const badReq = validateClientForm(SCHEMA, { mode: "a", count: "" });
  assert.equal(badReq.ok, false);
  const badSelect = validateClientForm(SCHEMA, { mode: "zzz", count: 3 });
  assert.equal(badSelect.ok, false);
  const needExtra = validateClientForm(SCHEMA, { mode: "b", count: 3 });
  assert.equal(needExtra.ok, false);
  const goodExtra = validateClientForm(SCHEMA, { mode: "b", count: 3, extra: "hello" });
  assert.equal(goodExtra.ok, true);
});

test("defaultValues 与 mergeDraftValues：默认值合并、导入草稿与用户屏幕值优先", () => {
  const dv = defaultValues(SCHEMA, { count: 5 });
  assert.equal(dv.mode, "a");
  assert.equal(dv.count, 5);
  assert.deepEqual(dv.pick, []);
  // 屏幕值为空或等于初始值时允许草稿值填入；用户屏幕明确改过的值优先保留
  const merged = mergeDraftValues(SCHEMA, { mode: "a", count: "" }, { count: 8, mode: "b" });
  assert.equal(merged.count, 8);
  const screenOverride = mergeDraftValues(SCHEMA, { mode: "b", count: 4 }, { count: 9 });
  assert.equal(screenOverride.count, 4);
  assert.equal(screenOverride.mode, "b");
});

test("historyOutcome 与 normalizeRailItem 覆盖 done/stopped/not_delivered/failed", () => {
  assert.equal(historyOutcome("done"), "done");
  assert.equal(historyOutcome("stopped"), "stopped");
  assert.equal(historyOutcome("not_delivered"), "not_delivered");
  assert.equal(historyOutcome("failed"), "failed");
  assert.equal(historyOutcome("interrupted"), "failed");
  assert.equal(historyOutcome("running"), "");
  const item = normalizeRailItem({ kind: "input", cp_id: 2, mode: "form", form_schema: SCHEMA, resolved: false }, false);
  assert.equal(item.kind, "input");
  assert.equal(item.labels.count, "数量");
});

test("groupRailItems：准备阶段组、expandable/open 规则与 outcome=done 全完成", () => {
  const steps = ["准备数据", "算结构", "纯步骤", "出报告"];
  const meta = [
    { deliverable: "d1" },
    {},
    { deliverable: "d3" },
    { deliverable: "d4" },
  ];
  const items = [
    { kind: "artifact", step: 0, filename: "a.txt", url: "/download/s/a.txt" },
    { kind: "artifact", step: 1, filename: "b.txt", url: "/download/s/b.txt" },
    { kind: "input", step: 2, cp: 3, resolved: false },
  ];
  const g = groupRailItems(items, steps, { current: 1, toggled: {}, outcome: "", meta });
  assert.equal(g[0].step, -1);
  assert.equal(g[0].state, "head");
  const s0 = g.find((x) => x.step === 0);
  const s1 = g.find((x) => x.step === 1);
  const s2 = g.find((x) => x.step === 2);
  assert.equal(s0.state, "done");
  assert.equal(s1.state, "current");
  assert.equal(s1.expandable, true); // 无 deliverable 但有产物也可展开
  const gPlain = groupRailItems([], ["纯步骤"], { current: 0, meta: [{}] });
  assert.equal(gPlain[1].expandable, false);
  assert.equal(s2.state, "pending");
  assert.equal(s2.open, true);
  const doneGroups = groupRailItems(items, steps, { current: 3, toggled: {}, outcome: "done", meta });
  assert.ok(doneGroups.filter((x) => x.step >= 0).every((x) => x.state === "done"));
});

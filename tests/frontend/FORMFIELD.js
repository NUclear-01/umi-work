// tests/frontend/FORMFIELD.js —— 由 devtools/frontend_slice.py --run FORMFIELD 执行。
// 每条断言都钉着一个真发生过的坑（B4 拆 `buildFormField` 时提出来的纯函数）。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) {
    __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
  }
}

// rows 必须是 textarea：单行 input 会吃掉换行，导入回填时几行数据糊成一串数字
const rows = fieldWidget({ key: "items", type: "rows" }, false);
eq(rows.widget, "rows", "rows 走多行控件");
eq(rows.tag, "textarea", "rows 的标签必须是 textarea（不是 input）");
eq(rows.newlineMark, " ⏎ ", "placeholder 里换行要看得见");

// file：值载体是隐藏 input + 上传选择器，形状由 widget=file 决定
eq(fieldWidget({ key: "model", type: "file" }, false).widget, "file", "file 走上传通道");

// select：指引模式不加空白项，且默认值必须真的被选中
const g = fieldWidget({ key: "t", type: "select", options: [{ value: "a" }, { value: "b" }], default: "b" }, true);
eq(g.blankOption, false, "指引里的 select 不加空白项");
eq(g.selected, "b", "默认值真的被选中");
const g0 = fieldWidget({ key: "t", type: "select", options: [{ value: "a" }, { value: "b" }] }, true);
eq(g0.selected, "a", "没写默认就选第一项（展示与提交值一致）");
const plain = fieldWidget({ key: "t", type: "select", options: [{ value: "a" }], default: "a" }, false);
eq(plain.blankOption, true, "普通表单的 select 要有「不选/默认」空项");
eq(plain.selected, "", "普通表单不预设选中：留空才等于「用默认」");

// select 但没给选项 ⇒ 退成文本框（现状保持，别悄悄变成空下拉）
eq(fieldWidget({ key: "t", type: "select", options: [] }, false).widget, "text",
   "没有选项的 select 退成文本");

// 数字：int 给 step=1（不给就能输小数，后端契约再打回来）
eq(fieldWidget({ key: "n", type: "int" }, false).step, "1", "int 必须 step=1");
eq(fieldWidget({ key: "n", type: "int" }, false).inputMode, "decimal", "int 弹数字键盘");
eq(fieldWidget({ key: "n", type: "number" }, false).step, "", "number 不限整数步长");
eq(fieldWidget({ key: "s", type: "text" }, false).type, "text", "文本就是 text");
eq(fieldWidget({ key: "s" }, false).widget, "text", "没写 type 的字段默认文本");

// 脏输入不许炸（字段来自后端事件，缺键是常态）
eq(fieldWidget(undefined, false).widget, "text", "字段整个缺失也不炸");
eq(fieldWidget({ type: "select" }, true).widget, "text", "options 不是数组也不炸");

# Format — 版式模板

本目录存放导出用的版式模板，由 `Framework/Workflow/Scripts/render-output.py` 使用（`phil:write export` 模式，规则见 `Framework/Plugin/skills/write/references/export.md`）。文风样本不在这里，在 `Private/Style/`。

## 模板组

模板按组存放。本目录顶层是默认组；每个子目录是另一组，例如 `serif/`。每组都可以包含 `handout.css`、`slides.css`、`reference.pptx` 和 `reference.docx` 四个文件，组里缺的文件会退回默认组的同名文件，并在检查报告里记一条警告。

每组还可以放两种可选文件，缺了不警告：`slides.lua` 或 `handout.lua` 是 Pandoc Lua 过滤器，生成 PDF 和 pptx（或 docx）时都会用；`slides.js` 或 `handout.js` 是脚本，只嵌进生成 PDF 用的 HTML。

生成 pptx 后，脚本按字符宽度估算每张“标题和内容”页的文字高度，放不下的页写入 PowerPoint 的自动缩小比例（`fontScale`）。PowerPoint 只在编辑文字时重新计算自动缩小，打开文件时按写入的比例显示，所以要预先写好。缩到 70% 以下的页在检查报告里记为 `slide-crowded`。

内容文件在 YAML 头里用 `template: serif` 选组，命令行的 `--template` 优先于 YAML 头。不写就用默认组。

| 组 | 用途 |
|---|---|
| 默认（顶层） | 通用模板：中文正文宋体，标题微软雅黑，墨蓝强调色 |
| `serif/` | 依作者本人的样本建立，是可选的模板之一，不替换默认组：幻灯片西文 Garamond、中文宋体；讲义西文 Palatino、中文宋体；引文中的中文一律用仿宋，讲义中的定义标签用楷体；全部黑字，不用强调色。幻灯片复刻作者样本所用的 PowerPoint 默认 Office 主题（见下）。讲义用文末注，不要求 Tufte 式旁注 |

`serif/` 的幻灯片：
- `reference.pptx` 由 `make-reference --template serif` 生成：页面 13.33 × 7.5 英寸，占位符位置和文字样式取 Office 主题的值（内容页标题 44 磅左对齐，正文 28/24/20 磅，各级都用“•”，行距 90%；首页标题 60 磅居中），主题字体 Garamond 加宋体。
- `slides.lua` 把块引用排成普通条目（引文前后的引号和出处照原文），并让 `[公式]{.nowrap}` 在 pptx 里不断行。括注出处（如 (Dretske, 1977, p. 252)）和页码区间（如 248–268）在两种格式里都不拆行。
- `slides.css` 按同样的尺寸排 PDF，`slides.js` 在文字放不下时逐级缩小字号，与 PowerPoint 的自动缩小一致。PDF 里段末尽量不留单字（`text-wrap: pretty`）；pptx 没有对应的控制，由 PowerPoint 自己断行。
- 字体：Office 自带 Garamond。没有装 Office 的电脑，PDF 依次退到 EB Garamond（开源复刻，本机已为当前用户安装）、Palatino；pptx 只认主题里写的 Garamond。

新建一组时：建子目录，放入样式表；运行 `render-output.py make-reference --template <组名>` 生成 pptx 和 docx 参考文件。字体和强调色写在脚本的 `REFERENCE_THEMES` 里。

与模板配套的几项：
- 引用格式：YAML 头写 `citations: apa`，正文引用排成 (Dretske, 1977, p. 250)，讲义文末附 APA 格式的参考文献；不写则用（作者，年份：页码）。
- 检查阈值：YAML 头可以用 `max-items`、`max-item-length`、`max-quote-length`、`max-pages` 覆盖默认值（5、24、40、2）。

## 默认组的文件

| 文件 | 用途 | 说明 |
|---|---|---|
| `handout.css` | A4 讲义（PDF） | 正文宋体配 Georgia，标题微软雅黑，墨蓝强调色；编号项连续编号，论题框，参考文献悬挂缩进 |
| `slides.css` | 16:9 幻灯片（PDF） | 每个一级标题一页，页码在右下；讲者备注不打印 |
| `reference.pptx` | 幻灯片（pptx） | 由 `render-output.py make-reference` 从 Pandoc 默认模板生成：主题字体设为微软雅黑，强调色 #1F3A5F |
| `reference.docx` | Word 文件 | 同上生成：西文 Times New Roman，中文宋体 |

两份样式表都把中文引号、破折号和省略号交给中文字体，避免用西文字体的窄引号。换字体或配色时，改样式表顶部的变量；改 pptx 和 docx 模板后，重新运行 `make-reference`，或直接用 PowerPoint、Word 编辑这两个文件的母版和样式。

## 依赖

- **Pandoc**（3.x，有签名）：脚本依次在 PATH、`PANDOC` 环境变量和 `%LOCALAPPDATA%\Programs\pandoc\` 中查找。
- **PDF**：用 Edge 或 Chrome 的无头模式打印 HTML，不需要 LaTeX。

## 可以放进来的其他东西

- 目标期刊的 LaTeX 类文件或 Word 模板
- 期刊的格式要求（作者指南的网页存档或文本）
- 已发表论文的 PDF 样张，仅供本地参考（`*.pdf` 不进 git）

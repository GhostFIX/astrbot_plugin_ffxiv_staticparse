# 第三方前端库（离线 vendored）

报告导出功能只使用本地静态文件，不访问任何 CDN / 外部网络。以下文件均为上游
发布包中的原版压缩文件，未做修改。

| 文件 | 版本 | 用途 | 许可证 | 上游 |
| --- | --- | --- | --- | --- |
| `html2canvas.min.js` | 1.4.1 | 把报告分页 DOM 渲染成 canvas | MIT | https://github.com/niklasvh/html2canvas |
| `jspdf.umd.min.js` | 2.5.1 | canvas 写入 A4 横版 PDF | MIT | https://github.com/parallax/jsPDF |
| `jszip.min.js` | 3.10.1 | 多张 PNG + `report.json` 打包 zip | MIT 或 GPL-3.0-or-later（本项目按 MIT 使用） | https://github.com/Stuk/jszip |

下载来源（2026-12，`cdn.jsdelivr.net` 对应 npm 发布包）：

- `https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js`
- `https://cdn.jsdelivr.net/npm/jspdf@2.5.1/dist/jspdf.umd.min.js`
- `https://cdn.jsdelivr.net/npm/jszip@3.10.1/dist/jszip.min.js`

SHA-256：

```text
e87e550794322e574a1fda0c1549a3c70dae5a93d9113417a429016838eab8cb  html2canvas.min.js
98ccf17aa10c20bb1301762618fcc9b6ab3a4e7f26b6071d64d0b41154df3875  jspdf.umd.min.js
acc7e41455a80765b5fd9c7ee1b8078a6d160bbbca455aeae854de65c947d59e  jszip.min.js
```

升级时请同步更新本表、`index.html` 中的引用以及三个文件的 SHA-256。

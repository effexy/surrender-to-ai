# AI朝 · 品牌资产

主标志是一方朱印：上「AI」下「朝」，取「AI 朝廷」之意。

| 文件 | 规格 | 用途 |
| --- | --- | --- |
| [`../site/assets/logo.svg`](../site/assets/logo.svg) | 矢量 SVG，默认显示 72×72 | 观礼台页眉、favicon、矢量母版 |
| [`logo-72.png`](./logo-72.png) | 72×72 透明底 PNG，7.5 KB | README 顶部标志（真实像素尺寸，任何 Markdown 预览器都不会放大） |
| [`avatar-512.png`](./avatar-512.png) | 512×512 PNG，102 KB | GitHub 账号 / 组织头像（上传后会按圆形裁切） |
| [`social-preview.png`](./social-preview.png) | 1280×640 PNG，168 KB | GitHub 仓库 Social preview 社交分享卡片 |
| [`join-court-official-32.png`](./join-court-official-32.png) | 32×32 圆形 PNG，2.6 KB | README「想入朝看看？」同行入口图标（红袍小官，可点击进入观礼台） |

## 设置说明

GitHub 的**仓库没有独立头像**：仓库列表、搜索结果和 Issue 旁显示的是仓库所属个人账号或组织的头像。仓库自身可定制的是 **Social preview**。

- **换上圆形头像**：在 GitHub 个人 Settings → Public profile → Avatar 上传 `avatar-512.png`（会影响该账号名下所有仓库）；或新建一个 GitHub Organization，上传同一张图作为组织头像，再把仓库转移过去。
- **设置仓库分享图**：仓库 Settings → General → Social preview → Edit → Upload an image，上传 `social-preview.png`。GitHub 暂未为社交预览图提供公开写入 API，只能在网页设置。
- **README 标志**：引用 `branding/logo-72.png`，真实像素只有 72×72；未使用原始 HTML 标签，因此纯 Markdown 预览也能正常显示。

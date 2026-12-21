# AI朝 · 品牌资产

主标志是一方朱印：上「AI」下「朝」，取「AI 朝廷」之意。

| 文件 | 规格 | 用途 |
| --- | --- | --- |
| [`../site/assets/logo.svg`](../site/assets/logo.svg) | 矢量 SVG，默认显示 72×72 | 仪表盘页眉、favicon、README 标志 |
| [`avatar-512.png`](./avatar-512.png) | 512×512 PNG，102 KB | GitHub 账号 / 组织头像（上传后会按圆形裁切） |
| [`social-preview.png`](./social-preview.png) | 1280×640 PNG，168 KB | GitHub 仓库 Social preview 社交分享卡片 |

## 设置说明

GitHub 的**仓库没有独立头像**：仓库列表、搜索结果和 Issue 旁显示的是仓库所属个人账号或组织的头像。仓库自身可定制的是 **Social preview**。

- **换上圆形头像**：在 GitHub 个人 Settings → Public profile → Avatar 上传 `avatar-512.png`（会影响该账号名下所有仓库）；或新建一个 GitHub Organization，上传同一张图作为组织头像，再把仓库转移过去。
- **设置仓库分享图**：仓库 Settings → General → Social preview → Edit → Upload an image，上传 `social-preview.png`。GitHub 暂未为社交预览图提供公开写入 API，只能在网页设置。
- **README 标志**：直接引用 `site/assets/logo.svg`，SVG 已设置默认宽高 72px，避免在 README 中显示过大。

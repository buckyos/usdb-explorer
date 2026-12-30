# USDB Explorer 客户端

[产品设计](product.md) · [双链浏览设计](dual-chain.md) · [双部署架构](architecture.md) · [读取契约](api.md) · [交付计划](delivery.md)

**用户安装一个 BuckyOS App 就能查链。** 用户也可以直接访问公开网站。两种入口共用自主设计的界面，远端 Explorer 提供查询服务。个人设备无需运行 USDBNode、Bitcoin、Blockscout 或数据库。远端不可用时，客户端会说明受影响的功能。

M1.1 与 M1.2 已接入分页、地址活动、交易详情、Bitcoin 锚点和历史矿工证。参见[构建与本地验收](m2.md)。[M1.3 双链关联索引](anchor-index.md)已接入双向查询、矿工证历史事件和可选的 Bitcoin Core 主网数据。[M1.4 局域网联调](m1-4.md)已核对真实测试网区块、交易与历史状态。新版网关使用隔离索引，正式 OOD 安装与真实登录仍待验收。

[M3.1 与 M3.2](delivery.md) 已在网站和 App 开发版接入矿工证中心、区块经济及新导航。可按 BTC 高度查看候选集，也可从一笔交易追溯本块费用分配和出块时的矿工证。M3.3 在「区块链」菜单下增加账户排行和内部交易，支持按地址和父交易查询调用记录。具体的[分页及字段说明](api.md)涵盖页内序号、调用位置与空结果。

以下保留 M0 产品评审基线，原型中的规划功能可能尚未接入开发版。

## 打开原型

在本地仓库用浏览器打开 [prototype/index.html](prototype/index.html)。保留仓库相对路径以加载已有的 USDB 标志。无需依赖安装或开发服务器。脚本仅访问本地样本，页面禁止发起网络请求。GitHub 的文件预览只展示源码。

要在其他设备上评审，可从仓库根目录导出单个 HTML 文件，内含样式、脚本、插图和标志。

```bash
mkdir -p dist
python3 -B docs/client/prototype/export.py > dist/usdb-explorer-m0.html
```

[公开网站 · 桌面预览](prototype/preview-1280.png) · [BuckyOS App · 窄屏预览](prototype/preview-390.png)

![公开网站离线原型](prototype/preview-1280.png)

## 五分钟评审

| 操作 | 观察点 |
| --- | --- |
| 搜索 `154516`，进入「区块经济」，点所选矿工证 | 区块哈希、费用和 BTC 快照分开呈现，浏览器后退能返回 |
| 选择「试一试」中的交易，进入接收地址并收藏 | 可从收藏重新访问地址。切换到 App，访客收藏不会带入 |
| 展开右上角网络 | 测试网展示预期身份。主网待开放。BTC 主网标识不改变 USDB 网络 |
| 在概览切换到「索引落后」「矿工证不可用」 | 分别检查可查询的最后高度、未知值和仍可用的页面 |
| 在详情切换到「同高哈希冲突」「数据源失联」「网络身份不符」 | 原详情撤下，能看到不同原因和恢复入口 |
| 在 BuckyOS 模式选择「会话过期」 | 私人内容隐藏，模拟重新登录后回到原页面 |

入口与场景选择器仅用于评审。数据在固定采样时刻生成，样本金额、相对时间和分配数值均不反映真实经济参数。收藏按入口存放在当前页面内存，刷新即清除。登录与恢复按钮只切换演示状态。

## 复核

在仓库根目录使用 Python 3.11+。第一条命令用 Node.js 和支持 Draft 2020-12 的 `jsonschema` 校验样本。第二条额外需要 Python Playwright 及其 Chromium。浏览器位于其他路径时可设 `EXPLORER_CHROMIUM`。缺少可选依赖或未指定浏览器评审开关时注意查看跳过项。

```bash
python3 -B tests/test_client_prototype.py -v
EXPLORER_PROTOTYPE_BROWSER=1 python3 -B tests/test_client_prototype.py -v
```

覆盖目录身份、响应样本及反例、搜索与关联跳转、收藏隔离、降级、过期会话以及 320 至 1280 像素的页面宽度。真实网络、真实登录、标准安装和升级另见[阶段验收](delivery.md)。

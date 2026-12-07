# OhMyZZZ

**绝区零一条龙的驱动盘管理插件。** 读取仓库，查看每张盘的留弃理由，再按需要计算配装或开启整理。

**[下载插件](https://github.com/EliNaCCa/OhMyZZZ/releases/tag/manager-v0.4.2)** · **[快速开始](#玩家快速开始)** · **[使用指南](docs/configuration.md)** · **[更新日志](drive_disc_manager/CHANGELOG.md)**

![OhMyZZZ 仓库界面示例，逐盘显示词条、留弃建议和理由](docs/images/warehouse.png)

*仓库示例。双击一张盘，可以看到完整词条、适用角色和留弃依据。*

## 玩家快速开始

1. **安装。** 在一条龙插件管理中安装仓库扫描器，再导入 `OhMyZZZ-版本号.zip`。[仓库扫描器](https://github.com/idk500/zzzod-plugin-inventory-scan) · [插件发布](https://github.com/EliNaCCa/OhMyZZZ/releases/tag/manager-v0.4.2)
2. **读库存。** 打开 OhMyZZZ 的「设置 → 运行设置」，选择下表中对应的方式。
3. **看建议。** 在「规则」更新订阅并核对角色、备用数量，再回「仓库」查看保留、弃置候选和待复核的盘。新账号默认只预览。

| 读取方式 | 从哪里开始 |
| --- | --- |
| **国服网络** | 在「规则」点「更新规则」检查 Scanner 版本。在「运行设置」点「打开读取器」，登录后回「仓库」点「读取仓库」核对张数。 |
| **国际服网络** | 在「运行设置」打开国际服读取器，开启 `Live export`，再回「仓库」读取。 |
| **游戏画面（OCR）** | 进入游戏后，在「仓库」点「扫描仓库」。 |

读取器的权限、兼容性和常见问题见[网络读取指南](docs/network-reader.md)。

## 刷盘之后

- **查留弃建议。** 按角色用途、套装、号位和主属性设置备用名额。想保护某张盘，可以点「始终保留这张」。
- **看新增盘。** 国服每日 OCR 会把核对过的新增盘累加到整理预览。经过网络校准后，以正式盘编号为准。
- **算配装。** 在「配队」保存方案并点「计算配装」。同一出场组一起分盘，避免重复占用同一张。

> [!NOTE]
> 国服读取器 1.0.0 已实机核对 1,434 张。日常 OCR 已实机核对 48 张新增盘，重跑无重复。断点续扫和末页通过实机短测，完整保存通过样本回放。自动标记、试强化和换装的插件端到端实机验收仍待完成。[验收记录](docs/player-requirements.md)

## 项目导航

| 去哪里 | 有什么 |
| --- | --- |
| [OhMyZZZ 插件](drive_disc_manager/README.md) | 一条龙界面、库存、留盘规则和配装的开发说明 |
| [OhMyZZZ-Scanner](https://github.com/EliNaCCa/OhMyZZZ-Scanner) | 国服与国际服读取组件、平台说明和下载入口 |
| [国服读取器](cn_reader/README.md) | 更新方法、Windows 发布包和源码包入口 |

## 来源与许可

驱动盘规则与角色攻略来自社区订阅，套装、词条和角色名称来自 Enka 游戏数据。[清理表](https://docs.google.com/spreadsheets/d/1ZIZa4zg0zkkPIP2TrHQaMw9XzjJLvO2iOpUAyREDFwY/edit?gid=133245023) · [角色攻略表](https://docs.google.com/spreadsheets/d/e/2PACX-1vTj2PaPq6Py_1B5fsOPj_Moc-tN_7mut7fICczI6lz1njyEIAInTnfB7lAraX4pYCRGNbaHGlIbFZ90/pubhtml)

OhMyZZZ 基于 idk500 的驱动盘清理插件，使用 GPL-3.0。国服读取器及其对应源码使用 AGPL-3.0-only。[插件上游](https://github.com/idk500/zzzod-plugin-disc-cleanup) · [插件许可证](LICENSE) · [国服读取器上游](https://github.com/Treageer/zzz-drive-exporter)

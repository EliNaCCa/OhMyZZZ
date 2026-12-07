# OhMyZZZ 插件开发

`drive_disc_manager/` 是装进绝区零一条龙的插件包，不是独立桌面程序。本页面向插件开发和发布维护者；玩家安装与使用请从[仓库首页](../README.md)开始。

## 目录与职责

| 文件或模块 | 职责 |
| --- | --- |
| `drive_disc_manager_factory.py`、`manager_app.py` | 一条龙应用入口、任务编排和登录前准备 |
| `settings.py`、各 `*_page.py` | 设置、仓库、规则、配队等界面 |
| `store.py`、`service.py`、`planner.py`、`reserve_policy.py` | 账号库存、预览、留弃计划和备用名额 |
| `scanner_adapter.py`、`scan_*.py`、`order_*.py` | 扫描器适配、OCR 读盘、获得顺序与断点续扫 |
| `marks.py`、`upgrade.py`、`manual_equip.py` | 标记、试强化和按需换装 |
| `optimizer.py`、`loadout.py`、`allocation.py` | 配装搜索、方案保存和多角色分配 |
| `cn_reader.py`、`cn_export.py`、`cn_live.py`、`cn_reader_release.py` | 国服库存读取、导入、变化接收和读取器版本管理 |
| `subscriptions.py`、`game_data.py` | 社区规则订阅与公开游戏数据 |
| `plugin.json` | 插件标识、版本和运行要求 |

套装字表与角色头像应使用同一份游戏数据。旧 OCR 套装名、当前套装键和国服盘编号切换时，手动保护与历史标记仍须关联原来的盘。

## 开发环境

- 从**仓库根目录**运行命令。
- `plugin.json` 要求 Python **3.11 或更高**。
- 离线冒烟不需要游戏、账号或服务器；涉及一条龙界面的集成检查使用一条龙自带 Python 环境。

常用的小样本检查：

```bash
python scripts/smoke.py
python scripts/salvage_rescan_smoke.py
python scripts/maintenance_smoke.py
python scripts/cn_reader_release_smoke.py
```

这些命令分别覆盖基础库存与决策、拆解后重扫、维护更新，以及独立国服读取器的选择、校验和回退。它们不是完整测试套件，也不代表实机验收。CI 当前执行的命令以[冒烟工作流](../.github/workflows/smoke.yml)为准。

## 打包与本地安装

生成玩家导入包：

```bash
python scripts/package_manager.py
```

版本取自 `drive_disc_manager/plugin.json`，输出为 `dist/OhMyZZZ-<版本>.zip` 和对应的 `.zip.sha256`。ZIP 保留 `drive_disc_manager/` 顶层目录，并加入插件许可证；不会打入 `__pycache__` 或 `.pyc`。

把**已经提交**的插件改动同步到本机一条龙，并在新进程中检查加载：

```bash
python scripts/install_local.py --home <一条龙安装目录> --base <本机已安装提交>
```

请用一条龙自带环境运行。`--base` 默认是 `HEAD^`；积累多个提交时应明确传入本机已安装的提交。脚本会拒绝未提交改动和安装目录里的其他修改，加载检查失败时恢复旧文件。

## 验证与贡献约定

1. 只运行与改动相关的小样本冒烟，不用离线测试替代真实游戏验收。
2. 玩家可见行为变化记入[更新日志](CHANGELOG.md)；实机通过、部分验证和未验证要分开写。
3. 当前需求及验收证据以[玩家需求与验收记录](../docs/player-requirements.md)为准，玩家操作见[配置示例](../docs/configuration.md)和[网络读取](../docs/network-reader.md)。
4. 不把读取到游戏内手动操作的变化，写成插件已经能自动执行该操作。

## 发布边界

插件使用 `manager-vX.Y.Z` 标签，由[插件发布工作流](../.github/workflows/release.yml)读取更新日志、运行检查并打包。国服读取器使用独立的 `cn-reader-vX.Y.Z` 标签、版本号和发布资产，两者不要求同版本或同时发布；构建方式见[`cn_reader/README.md`](../cn_reader/README.md)。

## 来源与许可

OhMyZZZ 基于 idk500 的[驱动盘清理插件](https://github.com/idk500/zzzod-plugin-disc-cleanup)开发，使用仓库根目录的 [GPL-3.0 许可证](../LICENSE)。独立国服读取器的上游程序及对应源码包使用 AGPL-3.0-only，不与插件许可证混写。

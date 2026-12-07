# OhMyZZZ 插件开发

`drive_disc_manager/` 是一条龙加载的插件包。它负责仓库预览、留盘规则、配装和游戏内整理。

**[玩家首页](../README.md)** · **[配置指南](../docs/configuration.md)** · **[更新日志](CHANGELOG.md)** · **[Scanner 仓库](https://github.com/EliNaCCa/OhMyZZZ-Scanner)**

## 从哪里改

| 想改什么 | 代码入口 |
| --- | --- |
| 插件入口、任务顺序、设置页 | [工厂](drive_disc_manager_factory.py) · [应用](manager_app.py) · [设置](settings.py) |
| 库存、留弃和备用规则 | [库存](store.py) · [预览](service.py) · [留弃计划](planner.py) · [备用名额](reserve_policy.py) |
| 游戏盘面、网格和获得顺序 | [Scanner OCR 组件](https://github.com/EliNaCCa/OhMyZZZ-Scanner/tree/master/ocr) · [增量扫描](recent_discs.py) · [全仓复核](full_review.py) |
| 标记、强化和配装 | [标记](marks.py) · [强化](upgrade.py) · [配装](allocation.py) · [换装](manual_equip.py) |
| 国服库存、字表和头像 | [读取器](cn_reader.py) · [国服导入](cn_export.py) · [版本更新](cn_reader_release.py) · [游戏数据](game_data.py) |

## 本地检查

从仓库根目录使用 Python 3.11 或更高版本。涉及一条龙界面的检查使用一条龙自带的 Python。

```sh
python scripts/smoke.py
python scripts/salvage_rescan_smoke.py
python scripts/maintenance_smoke.py
python scripts/cn_reader_release_smoke.py
```

四项分别覆盖库存决策、拆解对账、插件更新与回退、读取器版本校验。玩家可见改动记入更新日志，真实游戏操作按实际验收记录填写。[冒烟工作流](../.github/workflows/smoke.yml) · [验收记录](../docs/player-requirements.md)

## 打包与安装

```sh
python scripts/package_manager.py
```

生成 `dist/OhMyZZZ-<版本>.zip` 和 SHA-256 校验文件，版本来自 `plugin.json`。要把已提交的改动同步到本机，用一条龙的 Python 运行 `scripts/install_local.py`，并传入 `--home` 安装目录和 `--base` 已安装的提交。脚本会在新进程中检查加载。

插件使用 `manager-vX.Y.Z` 标签发布。国服读取器在 Scanner 仓库用 `cn-reader-vX.Y.Z` 标签独立发布。[插件工作流](../.github/workflows/release.yml) · [国服构建说明](https://github.com/EliNaCCa/OhMyZZZ-Scanner/tree/master/cn_reader)

插件沿用 idk500 驱动盘清理插件的 GPL-3.0 许可。[上游项目](https://github.com/idk500/zzzod-plugin-disc-cleanup) · [许可证](../LICENSE)

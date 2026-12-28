<h1 align="center">zb小程序</h1>

<div align="center">

作者：Ianzb

![Release Download](https://img.shields.io/github/downloads/Ianzb/program/total?style=flat-square)
[![Release Version](https://img.shields.io/github/v/release/Ianzb/program?style=flat-square)](https://github.com/Ianzb/program/releases/latest)
[![GitHub license](https://img.shields.io/github/license/Ianzb/program?style=flat-square)](LICENSE)
[![GitHub Star](https://img.shields.io/github/stars/Ianzb/program?style=flat-square)](https://github.com/Ianzb/program/stargazers)
[![GitHub Fork](https://img.shields.io/github/forks/Ianzb/program?style=flat-square)](https://github.com/Ianzb/program/network/members)
![GitHub Repo size](https://img.shields.io/github/repo-size/Ianzb/program?style=flat-square&color=3cb371)
[![GitHub Repo Languages](https://img.shields.io/github/languages/top/Ianzb/program?style=flat-square)](https://github.com/Ianzb/program/search?l=c%23)
[![Build Status](https://img.shields.io/endpoint.svg?url=https%3A%2F%2Factions-badge.atrox.dev%2FSteamTools-Team%2FSteamTools%2Fbadge%3Fref%3Ddevelop&style=flat-square)](https://actions-badge.atrox.dev/Ianzb/program/goto?ref=develop)
[![Bilibili](https://img.shields.io/badge/bilibili-Ianzb-blue.svg?style=flat-square&logo=bilibili)](https://space.bilibili.com/1043835434)

</div>

## 官网

<https://ianzb.github.io/program/>

## 简介

zb小程序是一款面向 Windows 的开源桌面工具箱，使用 Python 开发，界面基于 PySide6 与 PySide6-Fluent-Widgets。

程序本体负责插件管理、任务中心、设置与自动更新等基础能力，具体功能以插件形式提供。项目自 2022 年开始持续开发与迭代，目前仍在维护中。

## 主要特性

- **插件化架构**：功能以插件形式独立开发与安装，支持在线安装、更新、卸载与热重载；插件可声明所需运行库，由程序自动安装适配当前环境的 wheel 包。
- **任务中心**：统一承载插件创建的进度任务与下载任务，可从标题栏随时查看。
- **个性化外观**：支持浅色 / 深色 / 跟随系统主题、主题色、Mica 等窗口特效，以及托盘常驻与开机自启动。
- **自动更新**：内置版本检查与安装包更新。

## 内置插件

| 插件        | 说明                                                  | 目录                                       |
|-------------|-------------------------------------------------------|--------------------------------------------|
| 应用商店    | 一款简易的应用商店插件，支持360和腾讯应用中心的应用。 | [addon/appstore](addon/appstore)           |
| 文件整理    | 一款简易的文件整理清理插件。                          | [addon/filemanager](addon/filemanager)     |
| 南大选课    | 南京大学选课平台 GUI 抢课插件                         | [addon/njuxk](addon/njuxk)                 |
| 排座工具    | 一个随机排座工具。                                    | [addon/pySeatShuffle](addon/pySeatShuffle) |
| Seewo工具箱 | 为学校希沃白板设计的实用功能。                        | [addon/seewokit](addon/seewokit)           |

## 下载

<a href="https://drive.ianzb.cn/code/program/zbProgram_setup.exe" class="btn btn-light">安装包</a>  
<a href="https://drive.ianzb.cn/code/program/zbProgram.zip" class="btn btn-light">压缩包</a>

## 运行环境

- Windows 10/11

## 开发环境

本项目使用 [uv](https://docs.astral.sh/uv/) 管理 Python 与运行库，版本锁定见 `uv.lock`。

- Python 3.13+（见 `pyproject.toml` 与 `.python-version`）
- 同步环境：`uv sync`
- 源码运行：`uv run python zbProgram/main.pyw`
- 打包：`uv run script/release_build.py`（可选 `-v <版本号>`），随后使用 Inno Setup 编译 `script/setup.iss`

## 目录结构

- `zbProgram/`：主程序（入口、核心模块、界面）
- `addon/`：官方插件与插件示例
- `docs/`：项目文档；插件开发与 API 使用说明见 [docs/addon-api.md](docs/addon-api.md)
- `tests_njuxk/`：南大选课插件测试与人工实测清单
- `script/`：打包与发布脚本（Nuitka、Inno Setup 配置）
- `index.html` / `index.json`：更新日志与版本索引

## 插件开发

插件开发接口、`addon.json` 配置、生命周期与宿主 API 说明见 [docs/addon-api.md](docs/addon-api.md)，最小示例见 [addon/example](addon/example)。

## 许可证

[GPLv3](LICENSE)

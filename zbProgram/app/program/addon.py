from .manager import *

import shutil
import importlib.metadata as importlib_metadata

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version, InvalidVersion, parse as parse_version
from packaging.tags import sys_tags


class AddonManager:
    ADDON_OBJECT = {}  # 导入的插件的对象
    ADDON_MAIN_PAGE = {}

    # 常见“发行名 != 导入名”映射，用于导入可用性检查
    IMPORT_ALIASES = {
        "pillow": "PIL",
        "pycryptodome": "Crypto",
        "beautifulsoup4": "bs4",
        "pyyaml": "yaml",
        "opencv-python": "cv2",
        "scikit-learn": "sklearn",
        "python-dateutil": "dateutil",
    }

    def _try_import(self, package: str) -> bool:
        """尝试按发行名导入对应的模块，成功返回 True"""
        module_name = self.IMPORT_ALIASES.get(package.lower(), package.replace("-", "_"))
        try:
            importlib.import_module(module_name)
            return True
        except Exception:
            return False

    def _compatible_tag_set(self) -> set:
        """当前解释器可用的 (python tag, abi tag, platform tag) 集合"""
        try:
            return {(t.interpreter, t.abi, t.platform) for t in sys_tags()}
        except Exception:
            logging.warning(f"获取当前平台兼容标签失败：{traceback.format_exc()}")
            return set()

    def _is_compatible_wheel(self, filename: str) -> bool:
        """根据 wheel 文件名判断是否兼容当前平台与 Python 版本"""
        try:
            stem = os.path.basename(str(filename))
            if not stem.endswith(".whl"):
                return False
            parts = stem[:-4].split("-")
            # wheel 文件名从尾部取三段标签：...-{python tag}-{abi tag}-{platform tag}.whl
            # （distribution-version 之间可能存在可选 build tag，故不能从头部定索引）
            if len(parts) < 5:
                return False
            compatible = self._compatible_tag_set()
            if not compatible:
                return False
            for py in parts[-3].split("."):
                for abi in parts[-2].split("."):
                    for plat in parts[-1].split("."):
                        if (py, abi, plat) in compatible:
                            return True
            return False
        except Exception:
            return False

    def getOnlineAddonDict(self):
        """
        获取插件字典
        @return: 字典
        """
        try:
            response = zb.getUrl(program.ADDON_URL, headers=zb.REQUEST_HEADER)
            data = json.loads(response.text)
            logging.info("插件信息获取成功！")
            return data
        except:
            logging.warning(f"插件信息获取失败，报错信息：{traceback.format_exc()}！")

    def getAddonInfoFromUrl(self, url: str):
        """
        通过自述文件链接获取指定插件信息
        @param url: 自述文件链接
        @return: 信息
        """
        try:
            response = zb.getUrl(url, headers=zb.REQUEST_HEADER)
            data = json.loads(response.text)
            data["url"] = url
            logging.info(f"插件{data.get("name", "")}信息获取成功")
            return data
        except:
            logging.error(f"插件{url}信息获取失败，报错信息：{traceback.format_exc()}！")
            return {}

    def downloadAddonFromInfo(self, data: dict, progress=None):
        """
        通过插件自述文件数据链接获取指定插件信息
        @param data: 插件信息
        @param general_data: 基础链接（addon.json链接，仅文件为相对路径的时候需要）
        @param progress: 可选回调 progress(str)，用于向任务中心等上报安装阶段
        """

        def report(text):
            if progress:
                try:
                    progress(text)
                except Exception:
                    pass

        try:
            logging.info(f"正在下载插件{data.get("name", "")}！")
            report(f"正在下载插件包...")
            dir_path = zb.joinPath(program.ADDON_PATH, data.get("id", ""))
            zb.createDir(dir_path)
            with open(zb.joinPath(dir_path, "addon.json"), "w+", encoding="utf-8") as file:
                file.write(json.dumps(data, indent=2, ensure_ascii=False))
            result = zb.singleDownload(data.get("file", ""), dir_path, True, True)
            # packages can be like ["name==1.2","name>=1.0","name"]
            for package in data.get("packages", []):
                self.installPackage(package, progress=progress)
            if result:
                report("正在解压插件文件...")
                zb.extractZip(result, dir_path, True)
                logging.info(f"插件{data.get("name", "")}下载成功！")
                return True
            else:
                logging.error(f"插件{data.get("name", "")}下载失败！")
                return False
        except:
            logging.error(f"插件{data.get("name", "")}在下载与解压过程中发生错误，报错信息：{traceback.format_exc()}！")
            return False

    def getInstalledAddonInfo(self):
        """
        获取本地插件信息，格式为 {“插件id”:{自述文件字典数据}...}
        @return: 信息
        """
        try:
            data = {}
            for i in zb.walkDir(program.ADDON_PATH, True):
                if zb.isFile(zb.joinPath(i, "addon.json")):
                    try:
                        with open(zb.joinPath(i, "addon.json"), encoding="utf-8") as file:
                            addon_data = json.load(file)
                            key = addon_data.get("id", "")
                            if key:
                                data[key] = addon_data
                    except:
                        pass
            return data
        except:
            logging.error(f"获取本地插件信息失败，报错信息：{traceback.format_exc()}！")

    def _normalize_name(self, name: str) -> str:
        return name.replace("_", "-").lower()

    def _import_name(self, package: str) -> str:
        """发行名 → 导入名（处理 pillow→PIL / pycryptodome→Crypto 等别名）。"""
        return self.IMPORT_ALIASES.get(package.lower(), package.replace("-", "_"))

    def _find_dist_info_dir(self, target_dir: str, package: str):
        """在 target_dir 中按**规范化发行名精确匹配**定位该包的 dist-info/egg-info。

        只认「METADATA 的 Name 匹配」或「目录名以 `{normalized}-` 开头且以
        .dist-info/.egg-info 结尾」，**绝不子串匹配**——避免装 `onnx` 时误命中
        `onnxruntime`，也避免漏掉导入名不同的包（pillow→PIL）。找不到返回 None。
        """
        if not target_dir or not os.path.isdir(target_dir):
            return None
        normalized = self._normalize_name(package)
        try:
            entries = os.listdir(target_dir)
        except Exception:
            logging.warning(f"读取已安装包目录失败：{traceback.format_exc()}")
            return None
        for entry in entries:
            low = entry.lower()
            if not (low.endswith(".dist-info") or low.endswith(".egg-info")):
                continue
            if low.startswith(f"{normalized}-"):
                return os.path.join(target_dir, entry)
            path = os.path.join(target_dir, entry)
            name, _ver = self._read_version_from_distinfo(path)
            if name and self._normalize_name(name) == normalized:
                return path
        return None

    def _wheel_tags_from_distinfo(self, distinfo_path: str):
        """读取 dist-info/WHEEL 的 ``Tag:`` 行 → ``[(py, abi, plat), ...]``。

        无 WHEEL 文件返回 ``None``（表示非 wheel 安装，标签未知）。
        """
        wheel_file = os.path.join(distinfo_path, "WHEEL")
        if not os.path.isfile(wheel_file):
            return None
        tags = []
        try:
            with open(wheel_file, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.startswith("Tag:"):
                        parts = line.split(":", 1)[1].strip().split("-")
                        if len(parts) == 3:
                            tags.append(tuple(parts))
        except Exception:
            logging.warning(f"读取 WHEEL 标签失败：{traceback.format_exc()}")
            return None
        return tags or None

    def _dist_wheel_compatible(self, target_dir: str, package: str) -> bool:
        """校验 target_dir 中已安装该包的 wheel 标签是否兼容当前解释器/平台。

        - 找不到 dist-info → ``False``（未正确安装，应重装）；
        - 有 dist-info 但无 WHEEL（源码/egg 安装）→ ``True``（不因缺标签误杀）；
        - WHEEL 任一 ``Tag`` 命中当前 ``sys_tags()`` 兼容集 → ``True``，否则 ``False``。

        这是「错误平台/解释器 wheel 残留」的最后一道闸：即使别处能导入同名模块，
        只要 target_dir 里装的是 cp314/PyPy/macOS 等不兼容 wheel，也会被判定为
        不兼容并触发重装。
        """
        distinfo = self._find_dist_info_dir(target_dir, package)
        if distinfo is None:
            return False
        tags = self._wheel_tags_from_distinfo(distinfo)
        if not tags:
            return True
        compatible = self._compatible_tag_set()
        if not compatible:
            return False
        return any(tuple(tag) in compatible for tag in tags)

    def _remove_installed_from_dir(self, name: str, target_dir: str):
        """删除 target_dir 中属于该发行版的文件（dist-info/egg-info、导入名包目录、顶层模块文件）。

        只用**精确名**匹配（规范化发行名 + 导入名），不用子串——避免装 `onnx` 时
        误删 `onnxruntime`；同时覆盖「发行名 ≠ 导入名」的包（pillow→PIL、
        pycryptodome→Crypto），确保旧的原生扩展（.pyd）不会残留导致重装后仍坏。
        """
        if not target_dir or not os.path.isdir(target_dir):
            return
        normalized = self._normalize_name(name)
        import_name = self._import_name(name).lower()
        try:
            entries = list(os.listdir(target_dir))
        except Exception:
            logging.warning(f"清理已安装包时出错：{traceback.format_exc()}")
            return
        for entry in entries:
            low = entry.lower()
            if low.endswith(".dist-info") or low.endswith(".egg-info"):
                path = os.path.join(target_dir, entry)
                meta_name, _ver = self._read_version_from_distinfo(path)
                matched = (
                        low.startswith(f"{normalized}-")
                        or (meta_name and self._normalize_name(meta_name) == normalized)
                )
            else:
                # 包目录（导入名精确匹配）或顶层模块文件（导入名.py / 导入名.xxx）
                matched = (
                        low == import_name
                        or low == f"{import_name}.py"
                        or low.startswith(f"{import_name}.")
                )
            if not matched:
                continue
            path = os.path.join(target_dir, entry)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                    logging.info(f"删除已安装包: {path}")
                else:
                    os.remove(path)
                    logging.info(f"删除已安装文件: {path}")
            except Exception:
                logging.warning(f"删除已安装包时出错: {traceback.format_exc()}")

    def _read_version_from_distinfo(self, distinfo_path: str) -> tuple:
        """从 .dist-info 目录读取 Name 和 Version，如果找不到返回 (None, None)"""
        metadata_files = [os.path.join(distinfo_path, "METADATA"), os.path.join(distinfo_path, "PKG-INFO")]
        name = None
        version = None
        for mf in metadata_files:
            if os.path.isfile(mf):
                try:
                    with open(mf, "r", encoding="utf-8", errors="ignore") as f:
                        for line in f:
                            if line.startswith("Name:"):
                                name = line.split(":", 1)[1].strip()
                            elif line.startswith("Version:"):
                                version = line.split(":", 1)[1].strip()
                            if name and version:
                                return name, version
                except Exception:
                    continue
        return None, None

    def installPackage(self, package: str, target_dir: str = program.PACKAGE_PATH, progress=None):
        """
        安装包到 target_dir；支持 requirement 风格的 version specifier（例如 "pkg>=1.2" 或参数 version=">=1.2"），
        若已安装的版本满足 specifier 则跳过，否则删除 target_dir 下相关文件并重新下载 wheel 并解压到 target_dir。
        @param progress: 可选回调 progress(str)，用于向任务中心等上报安装阶段
        返回 True/False
        """

        def report(text):
            if progress:
                try:
                    progress(text)
                except Exception:
                    pass

        zb.createDir(target_dir)
        if target_dir not in sys.path:
            sys.path.insert(0, target_dir)

        spec = None

        if package and Requirement is not None:
            try:
                req = Requirement(package)
                package = req.name
                spec = req.specifier  # SpecifierSet
            except Exception:
                # 解析失败，回退为简单解析
                spec = None
                if "==" in package:
                    package, v = package.split("==", 1)
                    spec = SpecifierSet(f"=={v}") if SpecifierSet is not None else None
        elif package and Requirement is None:
            # packaging 不可用时，简单解析只支持 ==
            if "==" in package:
                package, v = package.split("==", 1)
                spec = None
                if SpecifierSet is not None:
                    spec = SpecifierSet(f"=={v}")
            else:
                # 无法解析复杂 specifier，则当作普通包名处理
                package = package
                spec = None

        # 读取 target_dir 中该发行版的已安装版本（精确匹配；不再从任意 dist-info 猜版本）
        target_dist = self._find_dist_info_dir(target_dir, package)
        installed_version = None
        if target_dist is not None:
            _meta_name, meta_version = self._read_version_from_distinfo(target_dist)
            installed_version = meta_version
        # target_dir 没有该包时，回退全局 importlib.metadata（宿主内置/其它 sys.path）
        if installed_version is None and importlib_metadata is not None:
            try:
                installed_version = importlib_metadata.version(package)
            except Exception:
                installed_version = None

        # 兼容性闸门：target_dir 里已有该 dist 时，其 wheel 标签必须兼容当前解释器/平台
        # （防止历史遗留的错误平台 wheel 因「别处能导入同名模块」而被永久跳过）
        target_wheel_ok = (
                target_dist is None
                or self._dist_wheel_compatible(target_dir, package)
        )
        if not target_wheel_ok:
            logging.warning(
                f"包{package}在{target_dir}中的 wheel 与当前 Python "
                f"{sys.version_info.major}.{sys.version_info.minor} 不兼容，将重新安装！"
            )

        # 检查是否满足 specifier
        if spec and installed_version:
            try:
                inst_v_raw = str(installed_version).strip()
                try:
                    v_inst = parse_version(inst_v_raw)
                    if spec.contains(v_inst, prereleases=True):
                        # 版本满足之外还要求：wheel 平台兼容 + 可导入（双保险）
                        if target_wheel_ok and self._try_import(package):
                            logging.info(f"包{package}已安装且满足版本要求{spec}！")
                            report(f"运行库 {package} 已就绪")
                            return True
                        reason = "wheel 不兼容当前平台/解释器" if not target_wheel_ok else "导入失败"
                        logging.warning(
                            f"包{package}版本{inst_v_raw}满足{spec}但{reason}，将移除并重新安装！"
                        )
                except InvalidVersion:
                    # 解析失败时回退为字符串匹配
                    if inst_v_raw in str(spec) and target_wheel_ok:
                        logging.info(f"包{package}已安装且满足版本要求{spec}！")
                        return True
            except Exception:
                pass
        else:
            # 如果没有 spec，且 wheel 兼容、能 import，则认为已存在
            if target_wheel_ok and self._try_import(package):
                logging.info(f"包{package}已存在！")
                report(f"运行库 {package} 已就绪")
                # 如果没有 spec，直接返回 True
                if not spec:
                    return True

        logging.info(f"正在安装{package}... 目标目录：{target_dir}")
        report(f"正在安装运行库 {package}...")

        # 需要重装：删除 target_dir 下该包的旧文件（版本不符 / wheel 不兼容 / 导入失败）
        self._remove_installed_from_dir(package, target_dir)
        logging.info(f"已清理 {target_dir} 中旧的包{package}，准备重新安装")

        # 使用 pypi_simple 找到合适的 wheel 链接
        from pypi_simple import PyPISimple
        class NewPyPISimple(PyPISimple):
            def __init__(self):
                super().__init__()

            def get_project_url(self, project: str) -> str:
                return super().get_project_url(project).replace("https://pypi.org/simple/", "https://mirrors.aliyun.com/pypi/simple/")

        with NewPyPISimple() as client:
            try:
                requests_page = client.get_project_page(package)
            except Exception:
                logging.error(f"无法获取包{package}的项目页面！")
                return False
        packages = requests_page.packages

        candidate_url = None
        best_ver = None
        # 遍历所有 wheel：先按当前平台/Python 版本过滤，再在兼容项中选取满足 specifier 的最高版本
        # 注意：循环变量不能沿用 package（外部 package 是包名字符串，后面日志与删除逻辑还要用）
        for dist in packages:
            if dist.package_type != "wheel":
                continue
            if not self._is_compatible_wheel(dist.filename):
                continue
            try:
                ver = parse_version(str(dist.version).strip())
            except Exception:
                ver = None
            if spec and ver is not None:
                try:
                    if not spec.contains(ver, prereleases=True):
                        continue
                except Exception:
                    if str(dist.version) not in str(spec):
                        continue
            if best_ver is None or (ver is not None and (best_ver is None or ver > best_ver)):
                best_ver = ver
                candidate_url = dist.url

        if not candidate_url:
            logging.error(f"未找到与当前平台和 Python 版本兼容的包{package}的 wheel（将跳过安装）！")
            return False

        result = zb.singleDownload(candidate_url, target_dir, True, True)
        if not result:
            logging.error(f"下载包{package}失败！")
            return False
        zb.extractZip(result, target_dir, True)
        # 解压后让 importlib 重新扫描目录（新装的包可能马上被导入）
        try:
            importlib.invalidate_caches()
        except Exception:
            pass
        # 安装后校验：解压出的 dist-info 的 wheel 标签必须兼容当前解释器/平台
        distinfo = self._find_dist_info_dir(target_dir, package)
        if distinfo is None:
            logging.warning(f"包{package}安装后未找到 dist-info，无法校验 wheel 标签！")
        elif not self._dist_wheel_compatible(target_dir, package):
            logging.error(
                f"包{package}安装后校验失败：{target_dir} 中的 wheel 与当前 Python "
                f"{sys.version_info.major}.{sys.version_info.minor} 不兼容！"
            )
            report(f"运行库 {package} 校验失败")
            return False
        logging.info(f"包{package}安装成功：{candidate_url.rsplit('/', 1)[-1]}")
        report(f"运行库 {package} 安装完成")
        return True


addonManager = AddonManager()

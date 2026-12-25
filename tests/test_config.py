"""config.py 单元测试。

测试路径检测逻辑（使用环境变量 mock，不依赖实际 Vivado 安装）。
"""

import os
import sys
from unittest.mock import patch

import pytest

from vivado_mcp.config import (
    _default_install_globs,
    find_vivado,
    get_vivado_version,
    normalize_path,
)


class TestNormalizePath:
    """路径标准化测试。"""

    def test_backslash_to_forward(self):
        assert normalize_path("C:\\Users\\test") == "C:/Users/test"

    def test_forward_slash_unchanged(self):
        assert normalize_path("/opt/vivado") == "/opt/vivado"

    def test_empty_string(self):
        assert normalize_path("") == ""


class TestDefaultInstallGlobs:
    """跨平台默认安装路径测试。"""

    def test_windows_globs(self):
        """Windows 平台返回 .bat 路径。"""
        with patch.object(sys, "platform", "win32"):
            globs = _default_install_globs()
            assert any("vivado.bat" in g for g in globs)
            assert any("D:/" in g for g in globs)

    def test_linux_globs(self):
        """Linux 平台返回无后缀路径。"""
        with patch.object(sys, "platform", "linux"):
            globs = _default_install_globs()
            assert any("/tools/Xilinx" in g for g in globs)
            assert any("/opt/Xilinx" in g for g in globs)
            assert all(".bat" not in g for g in globs)


    @pytest.mark.parametrize("platform", ["win32", "linux"])
    def test_new_layout_globs_come_after_old_ones(self, platform):
        """2025.x 起的 <版本>/Vivado 布局也要搜，但不能抢在旧布局前面。"""
        with patch.object(sys, "platform", platform):
            globs = _default_install_globs()
        new = [i for i, g in enumerate(globs) if "/*/Vivado/bin/" in g]
        old = [i for i, g in enumerate(globs) if "/Vivado/*/bin/" in g]
        assert any("/AMDDesignTools/*/Vivado/bin/" in g for g in globs)
        assert len(new) + len(old) == len(globs)
        assert max(old) < min(new)


class TestFindVivado:
    """Vivado 路径查找测试。"""

    def test_explicit_path(self, tmp_path):
        """显式传入的路径优先使用。"""
        fake = tmp_path / "vivado.bat"
        fake.write_text("fake")
        result = find_vivado(str(fake))
        assert "vivado.bat" in result

    def test_env_var(self, tmp_path):
        """VIVADO_PATH 环境变量被识别。"""
        fake = tmp_path / "vivado"
        fake.write_text("fake")
        with patch.dict(os.environ, {"VIVADO_PATH": str(fake)}):
            result = find_vivado()
            assert "vivado" in result

    def test_not_found_raises(self):
        """全部搜索失败时抛出 FileNotFoundError。"""
        with patch.dict(os.environ, {}, clear=True):
            with patch("vivado_mcp.config.shutil.which", return_value=None):
                with patch("vivado_mcp.config.glob.glob", return_value=[]):
                    with pytest.raises(FileNotFoundError, match="未找到"):
                        find_vivado()


    @pytest.mark.parametrize(
        ("installed", "expected"),
        [
            (["AMDDesignTools/2025.2/Vivado"], "2025.2"),
            (["Xilinx/2025.1/Vivado"], "2025.1"),
            (["AMDDesignTools/2025.1/Vivado", "AMDDesignTools/2025.2/Vivado"], "2025.2"),
            # 两种布局并存时，升级 vivado-mcp 不能改变原来选中的版本
            (["Xilinx/Vivado/2019.1", "AMDDesignTools/2025.2/Vivado"], "2019.1"),
        ],
    )
    def test_default_install_dirs(self, tmp_path, monkeypatch, installed, expected):
        """在真实目录树上跑默认搜索，两种安装布局都能找到并识别版本。"""
        for relative in installed:
            exe = tmp_path / relative / "bin" / "vivado"
            exe.parent.mkdir(parents=True)
            exe.write_text("fake")
        monkeypatch.setattr(sys, "platform", "linux")
        globs = [
            str(tmp_path) + g.removeprefix("/opt")
            for g in _default_install_globs()
            if g.startswith("/opt/")
        ]
        monkeypatch.setattr("vivado_mcp.config._default_install_globs", lambda: globs)
        monkeypatch.setattr("vivado_mcp.config.shutil.which", lambda name: None)
        monkeypatch.delenv("VIVADO_PATH", raising=False)

        assert get_vivado_version(find_vivado()) == expected


class TestGetVivadoVersion:
    """版本号提取测试。"""

    def test_extract_version(self):
        assert get_vivado_version("D:/Xilinx/Vivado/2019.1/bin/vivado.bat") == "2019.1"

    def test_linux_path(self):
        assert get_vivado_version("/opt/Xilinx/Vivado/2024.1/bin/vivado") == "2024.1"

    @pytest.mark.parametrize(
        "path",
        [
            "C:/AMDDesignTools/2025.2/Vivado/bin/vivado.bat",
            "/tools/Xilinx/2025.2/Vivado/bin/vivado",
        ],
    )
    def test_new_layout(self, path):
        assert get_vivado_version(path) == "2025.2"

    def test_unknown_format(self):
        assert get_vivado_version("/usr/local/bin/vivado") == "unknown"


class TestVivadoPathVariable:
    """VIVADO_PATH 写成目录或带引号很常见,以前会被悄悄忽略,然后用了别的版本。"""

    @pytest.fixture
    def exe(self, tmp_path):
        name = "vivado.bat" if sys.platform == "win32" else "vivado"
        path = tmp_path / "Vivado" / "2019.1" / "bin" / name
        path.parent.mkdir(parents=True)
        path.write_text("", encoding="utf-8")
        return path

    @pytest.mark.parametrize("form", [
        lambda p: str(p), lambda p: str(p.parent), lambda p: str(p.parent.parent),
        lambda p: f'"{p}"', lambda p: f" {p} ",
    ])
    def test_accepted_forms(self, exe, form):
        with patch.dict(os.environ, {"VIVADO_PATH": form(exe)}):
            assert find_vivado() == normalize_path(str(exe))

    def test_wrong_path_is_reported(self, tmp_path, caplog):
        with (
            patch.dict(os.environ, {"VIVADO_PATH": str(tmp_path / "missing")}),
            patch("vivado_mcp.config.shutil.which", return_value="/other/vivado"),
        ):
            assert find_vivado() == "/other/vivado"
        assert "VIVADO_PATH" in caplog.text and "missing" in caplog.text

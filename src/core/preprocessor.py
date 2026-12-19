"""
编译预处理：展开 \\import{文件名} 为对应文件内容。
"""
import re
from pathlib import Path

from src.core.mix import DIRECTIVE
from src.utils.frozen_path import get_app_root

# 库扫描位置：workspaces/lib，\import 在 base_dir 未找到时会在此查找
LIB_DIR = get_app_root() / "workspaces" / "lib"


def expand_imports(content: str, base_dir: Path | None, *, offsets: list[int] | None = None) -> str:
    """
    将 content 中的 \\import{文件名} 替换为对应文件内容。
    支持递归导入；检测循环导入并抛出异常。
    base_dir: 解析相对路径的基准目录（通常为工作区根或当前文件所在目录）。
    查找顺序：base_dir -> workspaces/lib
    """
    if base_dir is None or not base_dir.is_dir():
        if offsets is not None:
            offsets.extend(range(len(content)))
        return content

    def _resolve_path(filename: str) -> Path:
        """按 base_dir -> lib 顺序解析导入路径"""
        p = (base_dir / filename).resolve()
        if p.is_file():
            return p
        if LIB_DIR.is_dir():
            p_lib = (LIB_DIR / filename).resolve()
            if p_lib.is_file():
                return p_lib
        return p  # 返回原路径，让后续 read 抛 FileNotFoundError

    def _expand(text: str, visited: set[str]) -> str:
        pattern = re.compile(r"\\import\{([^{}]+)\}")
        result = []
        last_end = 0
        for m in pattern.finditer(text):
            result.append(text[last_end : m.start()])
            if not visited and offsets is not None:
                offsets.extend(range(last_end, m.start()))
            filename = m.group(1).strip()
            if not filename:
                result.append(m.group(0))
                if not visited and offsets is not None:
                    offsets.extend(range(m.start(), m.end()))
                last_end = m.end()
                continue
            resolved = _resolve_path(filename)
            try:
                canon = str(resolved.resolve())
            except OSError:
                canon = str(resolved)
            if canon in visited:
                raise ValueError(f"循环导入: {filename}")
            visited.add(canon)
            try:
                sub_content = resolved.read_text(encoding="utf-8")
            except FileNotFoundError:
                raise FileNotFoundError(f"导入文件不存在: {filename}")
            except OSError as e:
                raise OSError(f"无法读取导入文件 {filename}: {e}") from e
            # An imported part contributes notes, not a second master mixer.
            expanded = _expand(DIRECTIVE.sub("", sub_content), visited)
            visited.discard(canon)
            result.append(expanded)
            if not visited and offsets is not None:
                # Imported bars navigate to the directive in the current file.
                offsets.extend([m.start()] * len(expanded))
            last_end = m.end()
        result.append(text[last_end:])
        if not visited and offsets is not None:
            offsets.extend(range(last_end, len(text)))
        return "".join(result)

    return _expand(content, set())

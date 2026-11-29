"""路径与用户配置。

数据目录优先级：环境变量 FEED2LLM_HOME > 项目根目录下的 data/（便携模式，install.ps1 会创建）> ~/.feed2llm
配置文件：<数据目录>/config.json，键与命令行长参数同名（下划线形式），例如：
    {"output_dir": "D:/笔记/语料", "model": "large-v3-turbo", "proxy": "http://127.0.0.1:7890"}
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .util import log


def data_dir() -> Path:
    env = os.environ.get("FEED2LLM_HOME")
    if env:
        p = Path(env)
    else:
        portable = Path(__file__).resolve().parent.parent / "data"
        p = portable if portable.is_dir() else Path.home() / ".feed2llm"
    p.mkdir(parents=True, exist_ok=True)
    return p


def tmp_dir() -> Path:
    p = data_dir() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def model_dir() -> Path:
    env = os.environ.get("FEED2LLM_MODEL_DIR")
    p = Path(env) if env else data_dir() / "models"
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_output_dir() -> Path:
    desktop = Path.home() / "Desktop"
    return (desktop if desktop.is_dir() else Path.home()) / "feed2llm输出"


def load_config() -> dict:
    path = data_dir() / "config.json"
    if not path.exists():
        return {}
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError) as e:
        log.warning(f"配置文件 {path} 解析失败，已忽略：{e}")
        return {}

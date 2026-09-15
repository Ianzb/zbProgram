"""统一的列表加载指示卡：所有「加载 / 刷新列表」流程共用同一样式。

此前各页面的加载指示实现不一致：选课页与结果页在列表里放居中 ``LoadingCard``、
收藏页刷新占用时弹模态 ``LoadingMessageBox`` 遮罩。本模块把「列表内居中加载卡」
收敛为单一实现（``zbw.LoadingCard`` + 左右弹簧容器），各页面统一从这里创建与
移除，视觉与行为保持一致：加载卡插入 ``CardGroup``、完成后移除，不阻塞页面
交互，提示文本随场景传入。
"""
from __future__ import annotations

from qtpy.QtWidgets import QHBoxLayout, QWidget

import zbWidgetLib as zbw

#: 默认提示文案
DEFAULT_TEXT = "加载中..."


def make_loading_container(parent, text: str = DEFAULT_TEXT):
    """创建一个左右居中的加载卡容器（随后加入 ``CardGroup``）。

    返回 ``(container, card)``：``container`` 加入卡片组，``card`` 供调用方
    定制文案 / 进度值（不需要可忽略）。
    """
    container = QWidget(parent)
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addStretch(1)
    card = zbw.LoadingCard(container)
    card.setText(text)
    layout.addWidget(card)
    layout.addStretch(1)
    return container, card


def show_list_loading(group, wid: str, text: str = DEFAULT_TEXT, pos: int = -1):
    """向卡片组插入加载卡（``pos=0`` 表示插在列表最前，默认追加到末尾）。

    已存在同 id 加载卡时先移除再插入，保证不重复。
    """
    hide_list_loading(group, wid)
    container, _card = make_loading_container(group, text)
    group.addCard(container, wid=wid, pos=pos)


def hide_list_loading(group, wid: str):
    """从卡片组移除加载卡（不存在时静默忽略）。"""
    if group.getCard(wid) is not None:
        group.removeCard(wid)

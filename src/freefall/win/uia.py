"""UI Automation for the Windows agent backend (comtypes, UIAutomationCore).

Reads one window's control view into numbered elements with window-relative
rectangles, and acts on an element through its pattern (Invoke, Toggle,
SelectionItem, ExpandCollapse, Value, ScrollItem) without moving the pointer.

Element ids are UI Automation runtime ids ("42.9310088"), stable while the
element lives; the list index is only a shortcut for the tree just read.
"""
from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass, field
from typing import Any

from .windows import Window

_PATTERN_ACTIONS = {
    "invoke": ("UIA_InvokePatternId", "IUIAutomationInvokePattern", "Invoke"),
    "toggle": ("UIA_TogglePatternId", "IUIAutomationTogglePattern", "Toggle"),
    "select": ("UIA_SelectionItemPatternId", "IUIAutomationSelectionItemPattern", "Select"),
    "expand": ("UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern", "Expand"),
    "collapse": ("UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern", "Collapse"),
    "scroll_into_view": ("UIA_ScrollItemPatternId", "IUIAutomationScrollItemPattern", "ScrollIntoView"),
    "set_value": ("UIA_ValuePatternId", "IUIAutomationValuePattern", "SetValue"),
}
ACTIONS = sorted({*_PATTERN_ACTIONS, "focus"})

_ACTION_PROPS = {
    "invoke": "UIA_IsInvokePatternAvailablePropertyId",
    "toggle": "UIA_IsTogglePatternAvailablePropertyId",
    "select": "UIA_IsSelectionItemPatternAvailablePropertyId",
    "expand": "UIA_IsExpandCollapsePatternAvailablePropertyId",
    "value": "UIA_IsValuePatternAvailablePropertyId",
    "scroll_into_view": "UIA_IsScrollItemPatternAvailablePropertyId",
}
# Roles whose value text the agent needs (text fields and documents); reading
# ValuePattern for every element doubles the cost for nothing.
_VALUE_ROLES = {"edit", "document", "combobox", "spinner"}
_STRUCTURAL = {"pane", "group", "custom", "window", "titlebar", "separator", "scrollbar"}
MAX_TEXT = 200


@dataclass
class Element:
    index: int
    rid: str
    role: str
    name: str = ""
    value: str = ""
    aid: str = ""
    cls: str = ""
    enabled: bool = True
    offscreen: bool = False
    focused: bool = False
    password: bool = False
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    actions: list[str] = field(default_factory=list)
    depth: int = 0
    hwnd: int = 0
    obj: Any = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "i": self.index,
            "rid": self.rid,
            "role": self.role,
            "name": self.name,
            "value": self.value,
            "enabled": self.enabled,
            "rect": list(self.rect),
            "actions": self.actions,
        }
        if self.aid:
            out["aid"] = self.aid
        if self.focused:
            out["focused"] = True
        if self.password:
            out["password"] = True
        if self.depth:
            out["depth"] = self.depth
        return out

    def label(self) -> str:
        return f"{self.role} {self.name!r}".strip()


def _clean(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    s = " ".join(text.split())
    return s[:MAX_TEXT]


def _null(ptr: Any) -> bool:
    if ptr is None:
        return True
    try:
        return not ctypes.cast(ptr, ctypes.c_void_p).value
    except Exception:
        return False


class Automation:
    """One UI Automation client (create it on the thread that will use it)."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("UI Automation is available on Windows only")
        try:
            import comtypes
            import comtypes.client
        except ImportError as exc:  # pragma: no cover - dependency missing
            raise OSError("UI Automation needs comtypes: pip install 'freefall[win-agent]'") from exc
        comtypes.CoInitialize()
        try:
            comtypes.client.GetModule("UIAutomationCore.dll")
        except OSError as exc:
            raise OSError(f"could not load UIAutomationCore: {exc}") from exc
        import comtypes.gen.UIAutomationClient as UIA

        self.UIA = UIA
        self.raw = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
        self.walker = self.raw.ControlViewWalker
        self._roles = {
            getattr(UIA, name): name[len("UIA_") : -len("ControlTypeId")].lower()
            for name in dir(UIA)
            if name.startswith("UIA_") and name.endswith("ControlTypeId")
        }

    # ------------------------------------------------------------ reading
    def _children(self, node: Any) -> list[Any]:
        out: list[Any] = []
        try:
            child = self.walker.GetFirstChildElement(node)
        except Exception:
            return out
        for _ in range(2000):
            if _null(child):
                break
            out.append(child)
            try:
                child = self.walker.GetNextSiblingElement(child)
            except Exception:
                break
        return out

    def _prop(self, node: Any, prop_id: int) -> Any:
        try:
            return node.GetCurrentPropertyValue(prop_id)
        except Exception:
            return None

    def _describe(self, node: Any, depth: int, origin: tuple[int, int], with_actions: bool) -> Element:
        UIA = self.UIA
        role = self._roles.get(int(node.CurrentControlType), "unknown")
        rid = ""
        try:
            rid = ".".join(str(int(v)) for v in (node.GetRuntimeId() or ()))
        except Exception:
            pass
        rect = node.CurrentBoundingRectangle
        x = int(rect.left) - origin[0]
        y = int(rect.top) - origin[1]
        w = max(0, int(rect.right) - int(rect.left))
        h = max(0, int(rect.bottom) - int(rect.top))
        actions: list[str] = []
        if with_actions:
            for name, prop in _ACTION_PROPS.items():
                if self._prop(node, getattr(UIA, prop)) is True:
                    actions.append(name)
            if "value" in actions:
                actions.remove("value")
                actions.append("set_value")
            if self._prop(node, getattr(UIA, "UIA_IsKeyboardFocusablePropertyId")) is True:
                actions.append("focus")
        value = ""
        password = bool(getattr(node, "CurrentIsPassword", False))
        if role in _VALUE_ROLES and not password:
            try:
                unk = node.GetCurrentPattern(UIA.UIA_ValuePatternId)
                vp = unk.QueryInterface(UIA.IUIAutomationValuePattern)
                value = _clean(vp.CurrentValue)
            except Exception:
                value = ""
        return Element(
            index=0,
            rid=rid,
            role=role,
            name=_clean(node.CurrentName or ""),
            value=value,
            aid=_clean(node.CurrentAutomationId or ""),
            cls=_clean(node.CurrentClassName or ""),
            enabled=bool(node.CurrentIsEnabled),
            offscreen=bool(node.CurrentIsOffscreen),
            focused=bool(getattr(node, "CurrentHasKeyboardFocus", False)),
            password=password,
            rect=(x, y, w, h),
            actions=actions,
            depth=depth,
            hwnd=int(getattr(node, "CurrentNativeWindowHandle", 0) or 0),
            obj=node,
        )

    def elements(
        self,
        window: Window | int,
        *,
        max_elements: int = 200,
        max_depth: int = 12,
        origin: tuple[int, int] | None = None,
        include_offscreen: bool = False,
        with_actions: bool = True,
    ) -> list[Element]:
        """The window's control view as numbered elements, in reading order.

        Rectangles are relative to the window's top-left corner unless origin
        overrides it (e.g. the screenshot's origin after downscaling, with
        scale applied by the caller when it wants image pixels).
        """
        hwnd = int(getattr(window, "hwnd", window))
        window_obj = window if isinstance(window, Window) else None
        if origin is None:
            if window_obj is None:
                from .windows import from_hwnd

                window_obj = from_hwnd(hwnd)
            if window_obj is None:
                raise LookupError(f"no window with hwnd {hwnd}")
            origin = (window_obj.rect[0], window_obj.rect[1])
        # A Store app frame's own elements belong to the frame host; the app's
        # tree is under the CoreWindow child (window.ax_root).
        root_hwnd = (window_obj.ax_root if window_obj is not None else 0) or hwnd
        root = self.raw.ElementFromHandle(root_hwnd)
        if _null(root):
            raise LookupError(f"UI Automation has no element for hwnd {root_hwnd}")
        out: list[Element] = []
        stack: list[tuple[Any, int]] = [(root, 0)]
        while stack and len(out) < max_elements:
            node, depth = stack.pop()
            try:
                el = self._describe(node, depth, origin, with_actions)
            except Exception:
                continue  # a dead node: skip it and its subtree
            keep = (
                (include_offscreen or (not el.offscreen and el.rect[2] > 0 and el.rect[3] > 0))
                and (bool(el.name or el.value or el.actions or el.aid) or el.role not in _STRUCTURAL)
                and not (el.role == "text" and not el.name)
            )
            if keep:
                el.index = len(out) + 1
                out.append(el)
            if depth < max_depth:
                for child in reversed(self._children(node)):
                    stack.append((child, depth + 1))
        return out

    # ------------------------------------------------------------ acting
    def act(self, element: Element, action: str, text: str | None = None) -> str:
        """Run one pattern action on the element. Returns the method used."""
        node = element.obj
        if node is None:
            raise ValueError("the element has no live UI Automation object; read the tree again")
        return self.act_node(node, action, text)

    # ------------------------------------------------------------ at a point
    def node_actions(self, node: Any) -> list[str]:
        """Action names the node's current patterns support (no clicks, no focus change)."""
        UIA = self.UIA
        actions: list[str] = []
        for name, prop in _ACTION_PROPS.items():
            try:
                if node.GetCurrentPropertyValue(getattr(UIA, prop)) is True:
                    actions.append(name)
            except Exception:
                pass
        if "value" in actions:
            actions.remove("value")
            actions.append("set_value")
        return actions

    def node_pid(self, node: Any) -> int:
        try:
            return int(node.CurrentProcessId)
        except Exception:
            return 0

    def element_at_point(self, x: float, y: float) -> Any | None:
        """The UI Automation element at a physical screen point, or None."""
        from ctypes import wintypes

        try:
            node = self.raw.ElementFromPoint(wintypes.POINT(int(x), int(y)))
        except Exception:
            return None
        return None if _null(node) else node

    def act_node(self, node: Any, action: str, text: str | None = None) -> str:
        """Run one pattern action on a live UIA node. Returns the method used."""
        UIA = self.UIA
        if node is None:
            raise ValueError("the element has no live UI Automation object; read the tree again")
        if action == "focus":
            node.SetFocus()
            return "focus"
        spec = _PATTERN_ACTIONS.get(action)
        if spec is None:
            raise ValueError(f"unknown action {action!r}; known: {', '.join(ACTIONS)}")
        pattern_id_name, iface_name, method_name = spec
        try:
            unk = node.GetCurrentPattern(getattr(UIA, pattern_id_name))
        except Exception as exc:
            raise ValueError(f"this element has no {action} pattern ({exc})") from exc
        pat = unk.QueryInterface(getattr(UIA, iface_name))
        method = getattr(pat, method_name)
        if action == "set_value":
            if text is None:
                raise ValueError("set_value needs text")
            method(text)
        else:
            method()
        return method_name.lower()

    def _within(self, node: Any, root_hwnd: int) -> bool:
        """True when the node is the root element or one of its descendants."""
        try:
            root = self.raw.ElementFromHandle(int(root_hwnd))
        except Exception:
            return False
        if _null(root):
            return False
        try:
            root_rid = tuple(int(v) for v in (root.GetRuntimeId() or ()))
        except Exception:
            root_rid = ()
        cur = node
        for _ in range(128):
            try:
                rid = tuple(int(v) for v in (cur.GetRuntimeId() or ()))
            except Exception:
                rid = ()
            if root_rid and rid == root_rid:
                return True
            try:
                if self.raw.CompareElements(cur, root):
                    return True
            except Exception:
                pass
            try:
                cur = self.walker.GetParentElement(cur)
            except Exception:
                return False
            if _null(cur):
                return False
        return False

    def act_at(
        self,
        x: float,
        y: float,
        *,
        pid: int | None = None,
        action: str = "invoke",
        actions: tuple[str, ...] | None = None,
        root_hwnd: int | None = None,
    ) -> str | None:
        """Run the first supported pattern of the element under a point.

        Only elements of `pid` and, when `root_hwnd` is given, only the
        subtree of that window are touched (a sibling window of the same app
        never receives the action). Returns the UIA method used, or None when
        nothing actionable is there. Does not move the pointer or call
        SetForegroundWindow; a pattern itself may make the app activate.
        """
        node = self.element_at_point(x, y)
        if node is None:
            return None
        if pid is not None and self.node_pid(node) != int(pid):
            return None
        if root_hwnd is not None and not self._within(node, int(root_hwnd)):
            return None
        supported = self.node_actions(node)
        for wanted in actions or (action,):
            if wanted in supported:
                return self.act_node(node, wanted)
        return None


_LOCAL = threading.local()


def automation() -> Automation:
    """One Automation per thread (a UIA client belongs to one COM apartment)."""
    inst = getattr(_LOCAL, "automation", None)
    if inst is None:
        inst = Automation()
        _LOCAL.automation = inst
    return inst


def select(elements: list[Element], *, rid: str | None = None, index: int | None = None) -> Element:
    """Pick one element from a tree just read, by runtime id or by index."""
    if rid:
        hits = [e for e in elements if e.rid == rid]
        if not hits:
            raise LookupError(f"no element with rid {rid} in this tree; read the tree again")
        return hits[0]
    if index is not None:
        for e in elements:
            if e.index == index:
                return e
        raise LookupError(f"no element #{index} in this tree (1..{len(elements)})")
    raise ValueError("give --rid or --i")

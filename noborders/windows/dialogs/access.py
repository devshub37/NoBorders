"""Access control popovers and shared folders dialog for Windows Desktop."""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Callable, Optional

from ..controller import (
    HubController,
    canonical_access_policy,
    policy_summary,
)
from ..theme import THEME, make_scaler, resolve_fonts, styled_button


def _is_path_allowed_local(path: str, policy: dict[str, Any]) -> bool:
    clean = path.strip().strip("/")
    if not clean:
        return True
    root_id = clean.split("/", 1)[0]
    ar = policy.get("allowed_roots")
    ap = policy.get("allowed_paths")
    dp = policy.get("denied_paths") or []
    for d in dp:
        dc = str(d).strip().strip("/")
        if dc and (clean == dc or clean.startswith(dc + "/")):
            return False
    if ar is None and ap is None:
        return True
    if ar is not None and root_id in ar:
        return True
    if ap is not None:
        for a in ap:
            ac = str(a).strip().strip("/")
            if ac and (clean == ac or clean.startswith(ac + "/")):
                return True
    return False


def _has_denied_descendant_local(path: str, policy: dict[str, Any]) -> bool:
    clean = path.strip().strip("/")
    prefix = f"{clean}/"
    dp = policy.get("denied_paths") or []
    for d in dp:
        dc = str(d).strip().strip("/")
        if dc.startswith(prefix):
            return True
    return False


def _has_allowed_descendant_local(path: str, policy: dict[str, Any]) -> bool:
    clean = path.strip().strip("/")
    prefix = f"{clean}/"
    ap = policy.get("allowed_paths") or []
    for a in ap:
        ac = str(a).strip().strip("/")
        if ac.startswith(prefix) and _is_path_allowed_local(ac, policy):
            return True
    return False


def open_access_popover(
    *,
    root: tk.Tk,
    controller: HubController,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
    anchor: Optional[tk.Widget],
    title: str,
    initial_policy: Optional[dict[str, Any]],
    readonly_initial: bool = True,
    show_readonly: bool = True,
    show_apply_existing: bool = False,
    on_save: Callable[[dict[str, Any], bool, bool], None],
) -> None:
    """Open the folder/file tree access policy popover."""
    from . import center_dialog

    s = make_scaler(scale)
    font_family, _ = resolve_fonts()

    dlg = tk.Toplevel(root)
    dlg.title(title)
    dlg.configure(bg=THEME["ivory"])
    dlg.transient(root)
    dlg.grab_set()
    w, h = s(460), s(520)
    if anchor is not None and anchor.winfo_exists():
        try:
            ax = anchor.winfo_rootx()
            ay = anchor.winfo_rooty() + anchor.winfo_height() + 4
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            x = max(8, min(ax - w + anchor.winfo_width(), sw - w - 8))
            y = max(8, min(ay, sh - h - 24))
            dlg.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            center_dialog(root, dlg, 460, 520, scale, bump_ui_freq)
    else:
        center_dialog(root, dlg, 460, 520, scale, bump_ui_freq)

    base_pol = canonical_access_policy(initial_policy, readonly=readonly_initial)
    pol: dict[str, Any] = {
        "allowed_roots": list(base_pol["allowed_roots"]) if base_pol["allowed_roots"] is not None else None,
        "allowed_paths": list(base_pol["allowed_paths"]) if base_pol["allowed_paths"] is not None else None,
        "denied_paths": list(base_pol["denied_paths"]),
    }
    ro_var = tk.BooleanVar(value=bool(base_pol["readonly"]))
    apply_existing_var = tk.BooleanVar(value=False)
    expanded: set[str] = set()
    children_cache: dict[str, list[dict[str, Any]]] = {}
    loading_paths: set[str] = set()
    failed_paths: dict[str, str] = {}

    tk.Label(
        dlg,
        text=title,
        font=(font_family, 12, "bold"),
        fg=THEME["ink"],
        bg=THEME["ivory"],
    ).pack(anchor="w", padx=s(14), pady=(s(12), s(2)))
    tk.Label(
        dlg,
        text="Choose which folders and individual files can be accessed.",
        font=(font_family, 9),
        fg=THEME["muted"],
        bg=THEME["ivory"],
    ).pack(anchor="w", padx=s(14), pady=(0, s(8)))

    ctrl_row = tk.Frame(dlg, bg=THEME["ivory"])
    ctrl_row.pack(fill="x", padx=s(14), pady=(0, s(8)))
    if show_readonly:
        tk.Checkbutton(
            ctrl_row,
            text="View Only",
            variable=ro_var,
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
            activebackground=THEME["ivory"],
            selectcolor=THEME["white"],
            highlightthickness=0,
            cursor="hand2",
        ).pack(side="left")

    tree_outer = tk.Frame(
        dlg,
        bg=THEME["white"],
        highlightbackground=THEME["border_strong"],
        highlightthickness=1,
    )
    tree_outer.pack(fill="both", expand=True, padx=s(14), pady=(0, s(8)))
    tree_canvas = tk.Canvas(tree_outer, bg=THEME["white"], highlightthickness=0, bd=0)
    tree_sb = tk.Scrollbar(tree_outer, orient="vertical", command=tree_canvas.yview)
    tree_canvas.configure(yscrollcommand=tree_sb.set)
    tree_sb.pack(side="right", fill="y")
    tree_canvas.pack(side="left", fill="both", expand=True)
    tree_inner = tk.Frame(tree_canvas, bg=THEME["white"])
    tree_win = tree_canvas.create_window((0, 0), window=tree_inner, anchor="nw")
    tree_inner.bind("<Configure>", lambda _e: tree_canvas.configure(scrollregion=tree_canvas.bbox("all")))
    tree_canvas.bind("<Configure>", lambda e: tree_canvas.itemconfigure(tree_win, width=e.width))

    def _on_tree_mousewheel(event: Any) -> None:
        try:
            if not tree_canvas.winfo_exists():
                return
            bbox = tree_canvas.bbox("all")
            if not bbox or (bbox[3] - bbox[1]) <= tree_canvas.winfo_height():
                return
            delta = -1 if event.delta > 0 else 1
            tree_canvas.yview_scroll(delta, "units")
        except tk.TclError:
            pass

    def _bind_mousewheel_tree(widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", _on_tree_mousewheel, add="+")
        for child in widget.winfo_children():
            _bind_mousewheel_tree(child)

    tree_canvas.bind("<MouseWheel>", _on_tree_mousewheel, add="+")
    tree_inner.bind("<MouseWheel>", _on_tree_mousewheel, add="+")

    def request_children(path: str, *, force: bool = False) -> Optional[list[dict[str, Any]]]:
        if not force and path in children_cache:
            return children_cache[path]
        if path in loading_paths:
            return None
        loading_paths.add(path)
        failed_paths.pop(path, None)

        def _worker() -> None:
            entries: list[dict[str, Any]] = []
            err_msg: Optional[str] = None
            try:
                entries = controller.list_storage_entries(path)
            except Exception as exc:
                err_msg = str(exc)

            def _apply() -> None:
                loading_paths.discard(path)
                if err_msg is not None:
                    failed_paths[path] = err_msg
                else:
                    children_cache[path] = entries
                try:
                    if dlg.winfo_exists():
                        render_tree()
                except tk.TclError:
                    pass

            try:
                dlg.after(0, _apply)
            except (tk.TclError, RuntimeError):
                loading_paths.discard(path)

        threading.Thread(target=_worker, name="noborders-access-list", daemon=True).start()
        return None

    def set_allow_all() -> None:
        pol["allowed_roots"] = None
        pol["allowed_paths"] = None
        pol["denied_paths"] = []
        render_tree()

    def set_block_all() -> None:
        pol["allowed_roots"] = []
        pol["allowed_paths"] = None
        pol["denied_paths"] = []
        render_tree()

    def toggle_path(path: str, is_root: bool) -> None:
        clean = path.strip().strip("/")
        if not clean:
            return
        allowed_now = _is_path_allowed_local(clean, pol)
        roots = children_cache.get("", [])
        all_root_ids = [
            str(r.get("root_id") or r.get("path") or "").strip("/")
            for r in roots
            if (r.get("root_id") or r.get("path"))
        ]
        root_id = clean.split("/", 1)[0]
        if is_root:
            if pol["allowed_roots"] is None:
                pol["allowed_roots"] = list(all_root_ids)
            if allowed_now:
                pol["allowed_roots"] = [r for r in pol["allowed_roots"] if r != clean]
                pol["denied_paths"] = [d for d in pol["denied_paths"] if d != clean and not d.startswith(clean + "/")]
                if pol["allowed_paths"] is not None:
                    pol["allowed_paths"] = [
                        a for a in pol["allowed_paths"] if a != clean and not a.startswith(clean + "/")
                    ]
            else:
                if clean not in pol["allowed_roots"]:
                    pol["allowed_roots"].append(clean)
                pol["denied_paths"] = [d for d in pol["denied_paths"] if d != clean and not d.startswith(clean + "/")]
        else:
            if allowed_now:
                if pol["allowed_paths"] is not None:
                    pol["allowed_paths"] = [
                        a for a in pol["allowed_paths"] if a != clean and not a.startswith(clean + "/")
                    ]
                parent_allowed = (
                    pol["allowed_roots"] is None
                    or root_id in pol["allowed_roots"]
                    or any(clean.startswith(str(a).strip("/") + "/") for a in (pol["allowed_paths"] or []))
                )
                if parent_allowed:
                    if clean not in pol["denied_paths"]:
                        pol["denied_paths"].append(clean)
                    pol["denied_paths"] = [d for d in pol["denied_paths"] if d == clean or not d.startswith(clean + "/")]
            else:
                pol["denied_paths"] = [d for d in pol["denied_paths"] if d != clean and not d.startswith(clean + "/")]
                if pol["allowed_roots"] is not None and root_id not in pol["allowed_roots"]:
                    ap = list(pol["allowed_paths"] or [])
                    if clean not in ap:
                        ap.append(clean)
                    pol["allowed_paths"] = ap

        if (
            pol["allowed_roots"] is not None
            and all_root_ids
            and set(all_root_ids).issubset(set(pol["allowed_roots"]))
            and not pol["denied_paths"]
        ):
            pol["allowed_roots"] = None
            pol["allowed_paths"] = None
        render_tree()

    def toggle_expand(path: str) -> None:
        if path in expanded:
            expanded.remove(path)
        else:
            expanded.add(path)
            request_children(path)
        render_tree()

    def render_node(entry: dict[str, Any], depth: int, is_root: bool) -> None:
        path = str(entry.get("root_id") if is_root and entry.get("root_id") else entry.get("path") or "").strip("/")
        name = str(entry.get("name") or path)
        is_dir = bool(entry.get("is_dir") or is_root)
        allowed = _is_path_allowed_local(path, pol)
        partial = is_dir and (
            (allowed and _has_denied_descendant_local(path, pol))
            or (not allowed and _has_allowed_descendant_local(path, pol))
        )
        mark = "◐" if partial else ("☑" if allowed else "☐")
        row = tk.Frame(tree_inner, bg=THEME["white"])
        row.pack(fill="x", padx=(s(6 + depth * 16), s(6)), pady=s(1))
        if is_dir:
            tk.Button(
                row,
                text="▾" if path in expanded else "▸",
                command=lambda p=path: toggle_expand(p),
                font=(font_family, 9),
                fg=THEME["muted"],
                bg=THEME["white"],
                bd=0,
                relief="flat",
                width=2,
                cursor="hand2",
                activebackground=THEME["linen"],
            ).pack(side="left")
        else:
            tk.Label(row, text="  ", bg=THEME["white"], width=2).pack(side="left")
        tk.Button(
            row,
            text=f"{mark}  {name}",
            command=lambda p=path, ir=is_root: toggle_path(p, ir),
            font=(font_family, 9, "bold" if is_root else "normal"),
            fg=THEME["ink"] if (allowed or partial) else THEME["muted"],
            bg=THEME["white"],
            bd=0,
            relief="flat",
            anchor="w",
            cursor="hand2",
            activebackground=THEME["linen"],
        ).pack(side="left", fill="x", expand=True)
        if is_dir and path in expanded:
            if path in loading_paths and path not in children_cache:
                tk.Label(
                    tree_inner,
                    text="Loading…",
                    font=(font_family, 8),
                    fg=THEME["muted"],
                    bg=THEME["white"],
                ).pack(anchor="w", padx=(s(28 + depth * 16), s(6)), pady=s(2))
            elif path in failed_paths and path not in children_cache:
                tk.Label(
                    tree_inner,
                    text=f"Could not load folder ({failed_paths[path]})",
                    font=(font_family, 8),
                    fg=THEME["danger"],
                    bg=THEME["white"],
                ).pack(anchor="w", padx=(s(28 + depth * 16), s(6)), pady=s(2))
            else:
                for child in children_cache.get(path, []):
                    render_node(child, depth + 1, False)

    def render_tree() -> None:
        for w_child in tree_inner.winfo_children():
            try:
                w_child.destroy()
            except tk.TclError:
                pass
        if "" not in children_cache:
            if "" in failed_paths:
                tk.Label(
                    tree_inner,
                    text=f"Could not load shared folders: {failed_paths['']}",
                    font=(font_family, 9),
                    fg=THEME["danger"],
                    bg=THEME["white"],
                ).pack(anchor="w", padx=s(10), pady=s(10))
            else:
                request_children("")
                tk.Label(
                    tree_inner,
                    text="Loading shared folders…",
                    font=(font_family, 9),
                    fg=THEME["muted"],
                    bg=THEME["white"],
                ).pack(anchor="w", padx=s(10), pady=s(10))
            _bind_mousewheel_tree(tree_inner)
            return
        roots = children_cache[""]
        if not roots:
            tk.Label(
                tree_inner,
                text="No shared folders available.",
                font=(font_family, 9),
                fg=THEME["muted"],
                bg=THEME["white"],
            ).pack(anchor="w", padx=s(10), pady=s(10))
            _bind_mousewheel_tree(tree_inner)
            return
        for r in roots:
            render_node(r, 0, True)
        _bind_mousewheel_tree(tree_inner)

    styled_button(
        ctrl_row,
        text="Block All",
        command=set_block_all,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=8,
        bold=False,
        padx=8,
        pady=3,
        scale=scale,
    ).pack(side="right")
    styled_button(
        ctrl_row,
        text="Allow All",
        command=set_allow_all,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=8,
        bold=False,
        padx=8,
        pady=3,
        scale=scale,
    ).pack(side="right", padx=(0, s(6)))

    if show_apply_existing:
        tk.Checkbutton(
            dlg,
            text="Apply to all existing remembered devices",
            variable=apply_existing_var,
            font=(font_family, 9),
            fg=THEME["ink"],
            bg=THEME["ivory"],
            activebackground=THEME["ivory"],
            selectcolor=THEME["white"],
            highlightthickness=0,
            cursor="hand2",
        ).pack(anchor="w", padx=s(14), pady=(0, s(6)))

    btn_row = tk.Frame(dlg, bg=THEME["ivory"])
    btn_row.pack(fill="x", padx=s(14), pady=(0, s(12)))

    def _commit() -> None:
        ro = bool(ro_var.get())
        out_pol = canonical_access_policy(pol, readonly=ro)
        dlg.destroy()
        on_save(out_pol, ro, bool(apply_existing_var.get()))

    styled_button(
        btn_row,
        text="Save Access",
        command=_commit,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        scale=scale,
    ).pack(side="right")
    styled_button(
        btn_row,
        text="Cancel",
        command=dlg.destroy,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        bold=False,
        scale=scale,
    ).pack(side="right", padx=(0, s(8)))
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    render_tree()


def open_default_access_popover(
    *,
    root: tk.Tk,
    controller: HubController,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
    refresh_ui_now: Callable[[], None],
    show_toast: Callable[[str], None],
    anchor: Optional[tk.Widget] = None,
) -> None:
    """Open the default access policy popover for newly paired devices."""
    snap = controller.snapshot()
    cur_pol = canonical_access_policy(snap.get("default_access_policy"))

    def _save_default(pol_out: dict[str, Any], default_ro: bool, apply_existing: bool) -> None:
        try:
            controller.set_default_access_policy(
                pol_out,
                readonly=bool(default_ro),
                apply_to_existing=apply_existing,
            )
            controller.record_recent_option("Default Device Access")
            refresh_ui_now()
            show_toast("Default device access updated")
        except Exception as exc:
            messagebox.showerror("Default Access", str(exc))

    open_access_popover(
        root=root,
        controller=controller,
        scale=scale,
        bump_ui_freq=bump_ui_freq,
        anchor=anchor,
        title="Default Access for New Devices",
        initial_policy=cur_pol,
        readonly_initial=bool(cur_pol.get("readonly", True)),
        show_readonly=True,
        show_apply_existing=True,
        on_save=_save_default,
    )


def open_peer_access_popover(
    *,
    root: tk.Tk,
    controller: HubController,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
    refresh_ui_now: Callable[[], None],
    show_toast: Callable[[str], None],
    peer_id: str,
    name: str,
    policy: Optional[dict[str, Any]],
    readonly: bool,
    anchor: Optional[tk.Widget] = None,
) -> None:
    """Open the per-device access policy popover."""
    effective_pol = canonical_access_policy(policy, readonly=readonly)

    def _save_peer(pol_out: dict[str, Any], new_ro: bool, _apply_all: bool) -> None:
        try:
            saved = controller.set_peer_access_policy(peer_id, pol_out, readonly=new_ro)
            controller.record_recent_option("Device Access Control")
            refresh_ui_now()
            show_toast(f"{name}: {policy_summary(saved, new_ro)}")
        except Exception as exc:
            messagebox.showerror("Device Access", str(exc))

    open_access_popover(
        root=root,
        controller=controller,
        scale=scale,
        bump_ui_freq=bump_ui_freq,
        anchor=anchor,
        title=f"Access for {name}",
        initial_policy=effective_pol,
        readonly_initial=bool(effective_pol.get("readonly", True)),
        show_readonly=True,
        show_apply_existing=False,
        on_save=_save_peer,
    )


def open_folders_dialog(
    *,
    root: tk.Tk,
    controller: HubController,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
    show_toast: Callable[[str], None],
) -> None:
    """Open the Shared Folders management modal."""
    from . import center_dialog

    s = make_scaler(scale)
    font_family, _ = resolve_fonts()

    dlg = tk.Toplevel(root)
    dlg.title("Shared Folders")
    dlg.configure(bg=THEME["ivory"])
    dlg.transient(root)
    dlg.grab_set()
    center_dialog(root, dlg, 560, 440, scale, bump_ui_freq)

    tk.Label(
        dlg,
        text="Folders Shared With Linked Phones",
        font=(font_family, 13, "bold"),
        fg=THEME["ink"],
        bg=THEME["ivory"],
    ).pack(anchor="w", padx=s(18), pady=(s(16), s(4)))
    tk.Label(
        dlg,
        text="Phones can browse, upload, stream, and manage files inside these folders.",
        font=(font_family, 9),
        fg=THEME["muted"],
        bg=THEME["ivory"],
    ).pack(anchor="w", padx=s(18), pady=(0, s(10)))

    listbox = tk.Listbox(
        dlg,
        font=(font_family, 10),
        bg=THEME["white"],
        fg=THEME["ink"],
        selectbackground=THEME["brown"],
        selectforeground=THEME["white"],
        bd=0,
        relief="flat",
        highlightthickness=1,
        highlightbackground=THEME["border_strong"],
    )
    listbox.pack(fill="both", expand=True, padx=s(18), pady=(0, s(12)))

    displayed_roots: list[dict[str, Any]] = []

    def reload_roots() -> None:
        listbox.delete(0, "end")
        displayed_roots.clear()
        snap = controller.snapshot()
        for r in snap.get("roots", []):
            displayed_roots.append(r)
            tag = "Custom" if str(r.get("id", "")).startswith("custom_") else "System"
            listbox.insert("end", f" [{tag}]  {r.get('name')}   —   {r.get('real_path')}")

    def add_folder() -> None:
        chosen = filedialog.askdirectory(parent=dlg, title="Choose Folder or Drive to Share")
        if not chosen:
            return
        try:
            name = controller.add_custom_root(Path(chosen))
            reload_roots()
            show_toast(f"Added shared folder: {name}")
        except Exception as exc:
            messagebox.showerror("Shared Folders", str(exc), parent=dlg)

    def remove_selected() -> None:
        sel = listbox.curselection()
        if not sel:
            return
        item = displayed_roots[sel[0]]
        rid = str(item.get("id", ""))
        if not rid.startswith("custom_"):
            messagebox.showinfo("Shared Folders", "Only custom added folders can be removed here.", parent=dlg)
            return
        try:
            controller.remove_custom_root(rid)
            reload_roots()
        except Exception as exc:
            messagebox.showerror("Shared Folders", str(exc), parent=dlg)

    btn_row = tk.Frame(dlg, bg=THEME["ivory"])
    btn_row.pack(fill="x", padx=s(18), pady=(0, s(16)))
    styled_button(
        btn_row,
        text="+ Add Folder",
        command=add_folder,
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        scale=scale,
    ).pack(side="left")
    styled_button(
        btn_row,
        text="Remove Selected",
        command=remove_selected,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        bold=False,
        scale=scale,
    ).pack(side="left", padx=(s(8), 0))
    styled_button(
        btn_row,
        text="Done",
        command=dlg.destroy,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        scale=scale,
    ).pack(side="right")
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    reload_roots()

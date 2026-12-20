"""Manage downloaded photo Looks in a single Windows camera session."""

import ctypes
import os
import queue
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from look_files import Asset, valid_name
from look_icon import make_icon, preview_pgm, suggest_label
from look_session import LookSession
from looks_text import Text, english
from q3_registration import PairingIssue


INK = '#191a1c'
MUTED = '#61656b'
PAPER = '#ffffff'
CARD = '#f4f5f6'
RED = '#c92326'
FONT = 'Microsoft YaHei UI'
LANGUAGE_FILE = Path(os.environ['LOCALAPPDATA']) / 'Q3Looks' / 'language.txt'
PAIR_ACTION = '重新配对并连接'
GUIDE = Text(
    '开始连接会移除本机对应的旧蓝牙配对，移除后无法恢复。请在机身确认授权；如提示替换其他设备，请取消。\n'
    '配对后自动连接相机热点，无需输入密码。传输无需互联网，可能暂时断网。断开后恢复原 Wi-Fi。',
    'Connecting permanently removes this camera’s previous Bluetooth pairing on this PC. '
    'Confirm on the camera. Cancel if asked to replace another device.\n'
    'The app joins camera Wi-Fi automatically. No internet or password entry is needed. '
    'You may be offline until you disconnect and the app restores your previous Wi-Fi.')
ONLINE_GUIDE = Text(
    '当前使用相机 Wi-Fi，可管理滤镜或下载照片。断开连接或关闭主窗口后恢复原网络。',
    'Using camera Wi-Fi. Disconnect or close this window to restore your previous network.')


class _View:
    """Keep the last source caption, never rebuild widgets or replay a camera event."""
    def __init__(self, use_english):
        self.use_english = use_english
        self._captions = {}

    def tr(self, source):
        return english(source) if self.use_english else source

    def caption(self, widget, source, **options):
        self._captions[widget] = source
        widget.configure(text=self.tr(source), **options)
        return widget

    def set_language(self, use_english):
        self.use_english = use_english
        for widget, source in self._captions.items():
            widget.configure(text=self.tr(source))

    def label(self, parent, text, size=10, color=INK, weight='normal'):
        widget = tk.Label(parent, anchor='w', justify='left', font=(FONT, size, weight),
                          fg=color, bg=parent['bg'], bd=0, padx=0, pady=0)
        return self.caption(widget, text)

    def button(self, parent, px, text, command, color=INK):
        btn = tk.Button(parent, command=command, state='disabled',
                        bg=CARD, fg=color, activebackground='#e5e6e8', relief='flat', bd=0,
                        padx=px(12), pady=px(8), font=(FONT, 10, 'bold'), cursor='hand2')
        btn.pack(side='left', padx=(0, px(9)))
        return self.caption(btn, text)

    def language_button(self, parent, px, command):
        btn = tk.Button(parent, command=command, bg=CARD, fg=INK, activebackground='#e5e6e8',
                        font=(FONT, 9, 'bold'), width=8, pady=px(5), relief='flat', bd=0, cursor='hand2')
        return self.caption(btn, Text('English', '中文'))


def _camera(parent, px):
    art = tk.Canvas(parent, width=px(106), height=px(76), bg=CARD,
                    highlightthickness=0, bd=0)

    def draw(shape, coords, color=INK, fill='', width=1.5):
        shape(*(px(v) for v in coords), outline=color, fill=fill, width=px(width))

    box, oval = art.create_rectangle, art.create_oval
    draw(box, (16, 9, 32, 15), fill=PAPER)
    draw(box, (41, 10, 60, 15), fill=INK)
    draw(box, (5, 14, 101, 65), fill=PAPER, width=2)
    draw(box, (6, 30, 100, 61), fill='#e3e5e7', width=1)
    draw(box, (82, 18, 96, 26), fill=INK)
    draw(box, (69, 20, 75, 24), fill=INK)
    draw(oval, (16, 20, 23, 27), RED, RED)
    for r, fill in ((27, PAPER), (23, '#dfe1e4'), (19, INK), (12, '#42474e'), (8, INK)):
        draw(oval, (54-r, 42-r, 54+r, 42+r), fill=fill)
    draw(oval, (48, 35, 52, 39), PAPER, PAPER)
    return art


def _read(connect, events, stop, commands):
    # Only the Tk thread touches widgets, including during network restoration.
    def progress(message):
        events.put(('progress', message))

    try:
        session = LookSession(commands, events, stop)
        connect(progress, stop, fresh_pair=True, manage=session.run)
    except PairingIssue as exc:
        events.put(('pairing', str(exc)))
    except RuntimeError as exc:
        # Don't expose raw system errors in either language.
        message = str(exc)
        if not any('\u4e00' <= c <= '\u9fff' for c in message):
            message = Text(f'连接异常，请检查相机和 Wi-Fi（{type(exc).__name__}）。',
                           f'Connection failed. Check the camera and Wi-Fi ({type(exc).__name__}).')
        events.put(('error', message))
    except OSError as exc:
        events.put(('error', Text(f'相机连接中断，请检查相机及 Wi-Fi（{type(exc).__name__}）。',
                                  f'Connection lost. Check the camera and Wi-Fi ({type(exc).__name__}).')))
    except Exception as exc:
        events.put(('error', Text(f'相机会话异常（{type(exc).__name__}）。',
                                  f'Camera session error ({type(exc).__name__}).')))
    else:
        events.put(('disconnected', None))


class _Window(_View):
    def __init__(self, root, connect):
        try:
            use_english = LANGUAGE_FILE.read_bytes().strip() == b'en'
        except OSError:
            use_english = False
        super().__init__(use_english)
        self.root = root
        self.connect = connect
        self.worker = None
        self.closing = False
        self.online = False
        self.busy = False
        self.photo_window = None
        self.import_dialog = None
        self.items = {}
        self.capacity = 0
        self.events = queue.SimpleQueue()
        root.title('Q3 Looks')
        root.configure(bg=PAPER)
        root.protocol('WM_DELETE_WINDOW', self.close)
        scale = root.winfo_fpixels('1i') / 96

        def px(value):
            return round(value * scale)

        root.minsize(px(530), px(540))
        root.geometry(f'{px(624)}x{px(650)}')
        body = tk.Frame(root, bg=PAPER)
        body.pack(fill='both', expand=True, padx=px(28), pady=px(22))

        self.px = px
        header = tk.Frame(body, bg=PAPER)
        header.pack(fill='x', pady=(0, px(17)))
        self.label(header, 'Q3 Looks', 19, INK, 'bold').pack(side='left')
        self.language = self.language_button(header, px, self.toggle_language)
        self.language.pack(side='right', padx=(px(14), 0))
        self.badge = self.label(header, '未连接', 10, MUTED, 'bold')
        self.badge.pack(side='right')
        self.card = card = tk.Frame(body, bg=CARD, padx=px(17), pady=px(18))
        card.pack(fill='x')
        art = _camera(card, px)
        art.pack(side='left', padx=(0, px(14)))
        model = self.label(card, 'Leica Q3 43', 13, INK, 'bold')
        model.pack(side='left')
        self.action = tk.Button(card, command=self.act,
                                font=(FONT, 10, 'bold'), bg=INK, fg=PAPER,
                                activebackground='#373a3e', activeforeground=PAPER,
                                disabledforeground='#c3c6ca', relief='flat', bd=0,
                                width=18, pady=px(8), cursor='hand2')
        self.caption(self.action, PAIR_ACTION)
        self.action.pack(side='right')
        # Only the labelled button may start an operation that removes a bond.
        root.bind('<Escape>', self.cancel)

        self.status = self.label(body, '请先在相机上打开「Leica FOTOS → 配对」。', 10)
        self.status.pack(fill='x', pady=(px(15), px(6)))
        self.recovery = tk.Button(body, command=self.open_bluetooth, fg=INK,
                                  font=(FONT, 10, 'bold'), bg=CARD, relief='flat', bd=0,
                                  padx=px(10), pady=px(4), cursor='hand2')
        self.caption(self.recovery, '打开蓝牙设置')
        self.guide = self.label(body, GUIDE, 9, MUTED)
        self.guide.pack(fill='x')
        for line in (self.status, self.guide):
            line.bind('<Configure>', lambda e: e.widget.configure(wraplength=e.width))

        section = tk.Frame(body, bg=PAPER)
        section.pack(fill='x', pady=(px(24), px(6)))
        self.label(section, '已下载的照片滤镜', 12, INK, 'bold').pack(side='left')
        self.slots = self.label(section, '', 10, MUTED)
        self.slots.pack(side='right')
        self.timestamp = self.label(body, '尚未读取', 9, MUTED)
        self.timestamp.pack(fill='x', pady=(0, px(12)))
        tk.Frame(body, height=px(1), bg='#e5e6e8').pack(fill='x')

        tools = tk.Frame(body, bg=PAPER)
        tools.pack(side='bottom', fill='x', pady=(px(14), 0))

        self.reload = self.button(tools, px, '刷新', self.refresh)
        self.add = self.button(tools, px, '导入…', self.import_file)
        self.remove = self.button(tools, px, '删除…', self.delete, RED)
        self.photos = self.button(tools, px, '下载照片…', self.open_photos)
        area = tk.Frame(body, bg=PAPER)
        area.pack(fill='both', expand=True)
        self.empty = self.label(area, '连接后可查看和管理相机中的照片滤镜。', 10, MUTED)
        self.empty.place(relx=.5, rely=.5, anchor='center')
        style = ttk.Style(root)
        style.configure('Looks.Treeview', font=(FONT, 11), foreground=INK,
                        rowheight=px(38), background=PAPER, fieldbackground=PAPER)
        style.layout('Looks.Treeview', [('Treeview.treearea', {'sticky': 'nswe'})])
        style.map('Looks.Treeview', background=[('selected', '#e1e9f5')], foreground=[('selected', INK)])
        self.listing = ttk.Treeview(area, columns=('style', 'id'), show='tree', selectmode='browse',
                                    style='Looks.Treeview')
        self.listing.column('#0', minwidth=px(130), width=px(250))
        self.listing.column('style', width=px(120), stretch=False, anchor='center')
        self.listing.column('id', width=px(135), stretch=False, anchor='e')
        self.listing.bind('<<TreeviewSelect>>', self.update_controls)
        self.listing.tag_configure('stripe', background='#f8f9fa')
        self.scroll = ttk.Scrollbar(area, command=self.listing.yview)
        self.listing.configure(yscrollcommand=self.scroll.set)

    def toggle_language(self):
        self.set_language(not self.use_english)
        for key, row in self.items.items():
            self.listing.set(key, 'style', self.style_text(row.base))
        for child in (self.photo_window, self.import_dialog):
            if child:
                child.set_language(self.use_english)
        try:
            LANGUAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
            LANGUAGE_FILE.write_bytes(b'en' if self.use_english else b'zh')
        except OSError:
            parent = self.import_dialog.top if self.import_dialog else self.root
            messagebox.showwarning(self.tr('语言设置'), self.tr('语言已切换，但无法保存。下次打开时可能需要重新选择。'),
                                   parent=parent)

    def style_text(self, base):
        return self.tr({0: '标准', 1: '黑白'}.get(base, ''))

    def selected(self):
        selection = self.listing.selection()
        return self.items.get(selection[0]) if selection else None

    @property
    def ready(self):
        return self.online and not self.busy and not self.stop.is_set() and self.import_dialog is None

    def update_controls(self, event=None):
        self.photos.configure(state='normal' if self.ready else 'disabled')
        ready = self.ready and self.photo_window is None
        selected = ready and self.selected() is not None
        self.reload.configure(state='normal' if ready else 'disabled')
        self.add.configure(state='normal' if ready and len(self.items) < self.capacity else 'disabled')
        self.remove.configure(state='normal' if selected else 'disabled')

    def submit(self, text, operation, *args):
        photo_action = operation in ('photos', 'download')
        if not self.ready or photo_action != (self.photo_window is not None):
            return
        self.busy = True
        self.changing = operation in ('delete', 'import')
        self.caption(self.status, text, fg=INK)
        self.update_controls()
        self.commands.put((operation, args))

    def open_photos(self):
        if not self.ready:
            return
        if self.photo_window is None:
            self.photo_window = _PhotoWindow(self)
            self.photo_window.refresh()
        else:
            self.photo_window.top.deiconify()
            self.photo_window.top.lift()

    def refresh(self):
        self.submit('正在刷新滤镜列表…', 'refresh')

    def import_file(self):
        path = filedialog.askopenfilename(parent=self.root, title=self.tr('选择照片滤镜'), filetypes=[
            (self.tr('照片滤镜'), '*.cube *.q3look *.bin'), ('3D LUT', '*.cube'),
            (self.tr('Q3 滤镜包'), '*.q3look *.bin')])
        if path:
            self.submit('正在检查滤镜文件…', 'prepare', Path(path))

    def confirm_import(self, source, name, look_id):
        # Grab input without blocking poll(): the session can end during editing.
        if self.ready and self.photo_window is None:
            self.import_dialog = _ImportDialog(self, source, name, look_id)

    def close_children(self):
        if self.import_dialog:
            self.import_dialog.close()
        if self.photo_window:
            self.photo_window.dispose()

    def delete(self):
        selected = self.selected()
        if selected is None:
            return
        prompt = Text(f'确定从 Q3 43 删除「{selected.name}」（ID {selected.look_id}）？\n\n'
                      '此操作无法撤销，也不会自动备份。请先确认已保留原件。',
                      f'Delete “{selected.name}” (ID {selected.look_id}) from the Q3 43?\n\n'
                      'This cannot be undone. No backup will be created. Make sure you have the original file.')
        if messagebox.askyesno(self.tr('从相机删除滤镜'), self.tr(prompt),
                               icon=messagebox.WARNING, default=messagebox.NO, parent=self.root):
            self.submit(Text(f'正在删除「{selected.name}」…', f'Deleting “{selected.name}”…'), 'delete', selected)

    def act(self):
        if self.worker is None:
            self.start()
        else:
            self.cancel()

    def open_bluetooth(self):
        try:
            os.startfile('ms-settings:bluetooth')
        except OSError:
            self.caption(self.status, '请手动打开 Windows 设置 → 蓝牙和设备。', fg=RED)

    def start(self):
        if self.worker is not None:
            return
        self.recovery.pack_forget()
        self.stop = threading.Event()
        self.commands = queue.Queue()
        self.changing = False
        self.last_change = None
        self.caption(self.badge, '连接中', fg=MUTED)
        self.caption(self.action, '取消')
        self.caption(self.status, '正在准备重新配对…', fg=INK)
        self.worker = threading.Thread(target=_read, daemon=False,
                                       args=(self.connect, self.events, self.stop, self.commands))
        self.worker.start()
        self.root.after(60, self.poll)

    def cancel(self, event=None):
        if self.worker is None or self.stop.is_set():
            return
        self.stop.set()
        self.close_children()
        self.caption(self.action, '正在断开…' if self.online else '正在取消…', state='disabled', cursor='arrow')
        self.caption(self.badge, '正在结束', fg=MUTED)
        self.update_controls()
        self.caption(self.status, '正在等待当前操作结束并恢复 Wi-Fi…', fg=INK)

    def close(self):
        if self.worker is None:
            self.root.destroy()
        else:
            self.closing = True
            self.cancel()

    def poll(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                self.root.after(60, self.poll)
                return
            if kind in ('pairing', 'error', 'disconnected'):
                break
            if kind in ('done', 'issue') and self.changing:
                self.changing = False
                if self.stop.is_set():
                    self.last_change = (value, RED if kind == 'issue' else INK)
            if kind == 'leaving':
                self.busy = True
                self.close_children()
                self.caption(self.badge, '正在结束', fg=MUTED)
                self.caption(self.action, '正在断开…', state='disabled')
            elif kind == 'photo_batch':
                if self.photo_window and not self.stop.is_set():
                    self.photo_window.append(value)
                continue
            elif kind == 'catalog':
                self.show_result(*value)
                if not self.online and not self.stop.is_set():
                    self.online = True
                    self.caption(self.badge, '已连接', fg='#146a4e')
                    self.caption(self.guide, ONLINE_GUIDE)
                    self.caption(self.action, '断开连接')
                    self.caption(self.status, '可下载照片、导入新滤镜或删除已有滤镜。', fg=INK)
            elif not self.stop.is_set():
                if kind in ('done', 'issue', 'preview'):
                    self.busy = False
                if kind == 'preview':
                    self.caption(self.status, '已检查文件，尚未写入相机。', fg=INK)
                    self.confirm_import(*value)
                else:
                    if self.photo_window:
                        if kind in ('done', 'issue'):
                            self.photo_window.finish(value, kind == 'issue')
                        elif not self.photo_window.progress(value):
                            continue
                    self.caption(self.status, value, fg=RED if kind == 'issue' else INK)
            self.update_controls()

        # Terminal events are posted only after connect's cleanup has finished.
        self.worker.join()
        self.worker = None
        self.close_children()
        if self.closing:
            # Never hide an unknown write result or a failed restoration just
            # because the window was closed while the worker was still busy.
            if kind == 'error' and value != '已取消连接。':
                messagebox.showwarning(self.tr('结束相机会话'), self.tr(value), parent=self.root)
            elif self.last_change and self.last_change[1] == RED:
                messagebox.showwarning(self.tr('滤镜操作未确认'), self.tr(self.last_change[0]), parent=self.root)
            self.root.destroy()
            return
        was_online = self.online
        self.online = self.busy = False
        self.update_controls()
        self.caption(self.guide, GUIDE)
        self.caption(self.badge, '未连接', fg=MUTED)
        self.caption(self.action, PAIR_ACTION, state='normal', cursor='hand2')
        if kind == 'pairing' and not self.stop.is_set():
            self.caption(self.status, value, fg=RED)
            self.recovery.pack(after=self.status, anchor='w', pady=(0, 6))
        elif kind == 'error':
            self.caption(self.status, value, fg=RED)
        elif self.last_change:
            message, color = self.last_change
            self.caption(self.status, Text(f'{message} 已断开。', f'{english(message)} Disconnected.'), fg=color)
        elif was_online:
            self.caption(self.status, '已断开。下次连接请再次打开「Leica FOTOS → 配对」。', fg=INK)
        else:
            self.caption(self.status, '已取消连接。', fg=INK)

    def show_result(self, capacity, entries):
        previous = self.selected() if self.online else None
        self.capacity = capacity
        self.items = {str(row.handle): row for row in entries}
        stamp = datetime.now().strftime('%Y-%m-%d  %H:%M:%S')
        self.caption(self.timestamp, Text(f'上次读取  {stamp}', f'Last read  {stamp}'))
        slots = f'{capacity - len(entries)} / {capacity}'
        self.caption(self.slots, Text(f'剩余 {slots} 个位置', f'Slots available: {slots}'))
        self.listing.delete(*self.listing.get_children())
        if not entries:
            self.scroll.pack_forget()
            self.listing.pack_forget()
            self.caption(self.empty, '相机中还没有下载的 Look。')
            self.empty.place(relx=.5, rely=.5, anchor='center')
            return
        self.empty.place_forget()
        self.scroll.pack(side='right', fill='y')
        self.listing.pack(fill='both', expand=True)
        for i, (key, row) in enumerate(self.items.items()):
            style = self.style_text(row.base)
            self.listing.insert('', 'end', iid=key, text=row.name, values=(style, f'ID {row.look_id}'),
                                tags=('stripe',) if i % 2 else ())
            if previous == row:
                self.listing.selection_set(key)
                self.listing.see(key)


class _ImportDialog(_View):
    def __init__(self, app, source, name, look_id):
        super().__init__(app.use_english)
        self.app = app
        self.source = source
        self.look_id = look_id
        packaged = isinstance(source, Asset)
        px = app.px
        self.top = top = tk.Toplevel(app.root, bg=PAPER)
        top.title(self.tr('导入照片滤镜 · Q3 Looks'))
        top.transient(app.root)
        top.resizable(False, False)
        top.protocol('WM_DELETE_WINDOW', self.close)
        top.bind('<Escape>', lambda e: self.close())
        self.name = tk.StringVar(top, name)
        self.short = tk.StringVar(top, suggest_label(name))
        self.original = tk.BooleanVar(top, packaged)
        self.custom = False

        body = tk.Frame(top, bg=PAPER, padx=px(22), pady=px(18))
        body.pack()
        if packaged:
            details = '使用滤镜包中的 LUT'
        else:
            size = (Text('保留 17³ 网格', 'Keep 17³ grid') if source.size == 17 else
                    Text(f'将 {source.size}³ 网格转换为 17³', f'Resample {source.size}³ grid to 17³'))
            style = '黑白' if source.base.lower() == 'monochrome' else '标准'
            details = Text(f'{size} · {style}基础风格', f'{english(size)} · {english(style)} base')
        description = Text(f'ID {look_id} · {details}', f'ID {look_id} · {english(details)}')
        self.label(body, description, 10, MUTED).pack(anchor='w', pady=(0, px(14)))
        form = tk.Frame(body, bg=PAPER)
        form.pack(fill='x')
        fields = tk.Frame(form, bg=PAPER)
        fields.pack(side='left', padx=(0, px(20)))
        self.label(fields, '机身显示名称', 10, INK, 'bold').pack(anchor='w')
        self.name_entry = ttk.Entry(fields, textvariable=self.name, width=26, font=(FONT, 11),
                                    state='readonly' if packaged else 'normal')
        self.name_entry.pack(fill='x', pady=(px(4), px(12)))
        self.label(fields, '图标短字', 10, INK, 'bold').pack(anchor='w')
        row = tk.Frame(fields, bg=PAPER)
        row.pack(fill='x', pady=(px(4), 0))
        self.short_entry = ttk.Entry(row, textvariable=self.short, width=7, font=(FONT, 11))
        self.short_entry.pack(side='left')
        self.label(row, '1–4 位英文字母或数字', 9, MUTED).pack(side='left', padx=px(8))
        if packaged:
            self.keep_original = tk.Checkbutton(fields, variable=self.original,
                                                command=self.refresh, font=(FONT, 10), fg=INK,
                                                bg=PAPER, activebackground=PAPER, padx=0)
            self.caption(self.keep_original, '保留滤镜包原图标')
            self.keep_original.pack(anchor='w', pady=(px(8), 0))
        panel = tk.Frame(form, bg=CARD, padx=px(10), pady=px(10))
        panel.pack(side='right')
        self.label(panel, '机身菜单图标', 9, MUTED).pack(anchor='w', pady=(0, px(6)))
        box = tk.Frame(panel, width=180, height=90, bg=PAPER)
        box.pack()
        self.preview = tk.Label(box, bg=PAPER, bd=0)
        self.preview.place(relwidth=1, relheight=1)
        self.status = self.label(body, '', 9, MUTED)
        self.status.configure(wraplength=px(430))
        self.status.pack(fill='x', pady=px(14))
        footer = tk.Frame(body, bg=PAPER)
        footer.pack(fill='x')
        self.language = self.language_button(footer, px, app.toggle_language)
        self.language.pack(side='left')
        buttons = tk.Frame(footer, bg=PAPER)
        buttons.pack(side='right')
        self.cancel = self.button(buttons, px, '取消', self.close)
        self.cancel.configure(state='normal', default='active')
        self.confirm = self.button(buttons, px, '导入', self.accept)
        self.confirm.configure(bg=INK, fg=PAPER, activebackground='#373a3e', activeforeground=PAPER)
        self.cancel.bind('<Return>', lambda e: self.close())
        self.confirm.bind('<Return>', lambda e: self.confirm.invoke())
        self.name_trace = self.name.trace_add('write', self.name_changed)
        self.short_trace = self.short.trace_add('write', self.short_changed)
        self.refresh()
        top.grab_set()
        self.cancel.focus_set()

    def set_language(self, use_english):
        super().set_language(use_english)
        self.top.title(self.tr('导入照片滤镜 · Q3 Looks'))

    def name_changed(self, *_):
        name = self.name.get().strip()
        if not self.custom and valid_name(name):
            self.short.set(suggest_label(name))  # Also runs short_changed synchronously.
            self.custom = False
        else:
            self.refresh()

    def short_changed(self, *_):
        self.custom = True
        self.refresh()

    def refresh(self):
        name = self.name.get().strip()
        original = self.original.get()
        self.short_entry.configure(state='disabled' if original else 'normal')
        try:
            if not valid_name(name):
                raise ValueError('名称须为 1–64 位英文字母、数字、空格、短横线或下划线。')
            icon = self.source.icon if original else make_icon(name, self.short.get())
            self.image = tk.PhotoImage(master=self.top, data=preview_pgm(icon), format='PPM')
        except ValueError as exc:
            self.icon = None
            self.preview.configure(image='')
            self.caption(self.status, str(exc), fg=RED)
            self.confirm.configure(state='disabled')
            return
        self.icon = icon
        self.preview.configure(image=self.image)
        self.caption(self.status, '占用 1 个位置，不覆盖或启用其他滤镜。', fg=MUTED)
        self.confirm.configure(state='normal')

    def accept(self):
        if self.app.import_dialog is not self or self.icon is None:
            return
        name = self.name.get().strip()
        self.close()
        self.app.submit(Text(f'正在导入「{name}」…', f'Importing “{name}”…'),
                        'import', self.source, name, self.look_id, self.icon)

    def close(self):
        self.name.trace_remove('write', self.name_trace)
        self.short.trace_remove('write', self.short_trace)
        self.app.import_dialog = None
        self.top.destroy()
        self.app.update_controls()


def _size_text(size):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{size} B' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024


class _PhotoWindow(_View):
    """A single session's photos. All camera I/O goes through the main queue."""

    def __init__(self, app):
        super().__init__(app.use_english)
        self.app = app
        self.items = {}
        self.visible = 0
        self.cancel_event = None
        self.closing = False
        px = app.px
        self.top = top = tk.Toplevel(app.root, bg=PAPER)
        top.transient(app.root)
        top.geometry(f'{px(720)}x{px(550)}')
        top.minsize(px(560), px(380))
        top.protocol('WM_DELETE_WINDOW', self.close)
        top.bind('<Escape>', lambda e: self.request_cancel() if self.cancel_event else self.close())

        body = tk.Frame(top, bg=PAPER)
        body.pack(fill='both', expand=True, padx=px(24), pady=px(20))
        header = tk.Frame(body, bg=PAPER)
        header.pack(fill='x', pady=(0, px(14)))
        self.label(header, '相机照片', 16, INK, 'bold').pack(side='left')
        self.language = self.language_button(header, px, app.toggle_language)
        self.language.pack(side='right', padx=(px(14), 0))
        self.format = ttk.Combobox(header, state='readonly', width=7, font=(FONT, 10))
        self.format.pack(side='right')
        self.format.bind('<<ComboboxSelected>>', self.filter_items)
        self.label(header, '格式', 10, MUTED).pack(side='right', padx=px(8))

        tools = tk.Frame(body, bg=PAPER)
        tools.pack(side='bottom', fill='x', pady=(px(14), 0))
        self.reload = self.button(tools, px, '刷新', self.refresh)
        self.select_all = self.button(tools, px, '全选', self.select_visible)
        self.cancel = self.button(tools, px, '取消', self.request_cancel, RED)
        self.download = tk.Button(tools, command=self.choose_folder,
                                  font=(FONT, 10, 'bold'), bg=INK, fg=PAPER, state='disabled',
                                  activebackground='#373a3e', activeforeground=PAPER,
                                  disabledforeground='#c3c6ca', relief='flat', bd=0,
                                  padx=px(20), pady=px(8), cursor='hand2')
        self.caption(self.download, '下载所选…')
        self.download.pack(side='right')
        self.status = self.label(body, '')
        self.status.pack(side='bottom', fill='x', pady=(px(12), 0))
        self.status.bind('<Configure>', lambda e: e.widget.configure(wraplength=e.width))
        info = tk.Frame(body, bg=PAPER)
        info.pack(side='bottom', fill='x', pady=(px(10), 0))
        self.count = self.label(info, '', 9, MUTED)
        self.count.pack(side='left')
        hint = self.label(info, '按 Ctrl 或 Shift 多选 · 同名文件自动编号，不覆盖', 9, MUTED)
        hint.configure(wraplength=px(340), justify='right')
        hint.pack(side='right')

        style = ttk.Style(top)
        style.configure('Photos.Treeview', font=(FONT, 10), foreground=INK,
                        rowheight=px(32), background=PAPER, fieldbackground=PAPER)
        style.configure('Photos.Treeview.Heading', font=(FONT, 10, 'bold'))
        style.map('Photos.Treeview', background=[('selected', '#e1e9f5')], foreground=[('selected', INK)])
        self.listing = tree = ttk.Treeview(body, columns=('name', 'captured', 'size'), show='headings',
                                          selectmode='extended', style='Photos.Treeview')
        for key, width, anchor in (('name', 270, 'w'), ('captured', 190, 'center'), ('size', 105, 'e')):
            tree.heading(key, anchor=anchor)
            tree.column(key, width=px(width), minwidth=px(90), stretch=key == 'name', anchor=anchor)
        tree.tag_configure('stripe', background='#f8f9fa')
        tree.bind('<<TreeviewSelect>>', self.update_controls)
        tree.bind('<Control-a>', self.select_visible)
        scroll = ttk.Scrollbar(body, command=tree.yview)
        scroll.pack(side='right', fill='y')
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill='both', expand=True)
        self.localize_list()

    def set_language(self, use_english):
        super().set_language(use_english)
        self.localize_list()

    def localize_list(self):
        self.top.title(self.tr('下载照片 · Q3 Looks'))
        # Change only the captions, not the filter, selection, or in-flight transfer.
        selected = max(0, self.format.current())
        self.format.configure(values=(self.tr('全部'), 'JPG', 'DNG'))
        self.format.current(selected)
        for key, title in (('name', '文件名'), ('captured', '拍摄时间'), ('size', '大小')):
            self.listing.heading(key, text=self.tr(title))

    def update_controls(self, event=None):
        selected = len(self.listing.selection())
        count = f'{selected} / {self.visible}'
        self.caption(self.count, Text(f'已选 {count} 张', f'Selected: {count}'))
        ready = self.app.ready
        self.reload.configure(state='normal' if ready else 'disabled')
        self.select_all.configure(state='normal' if ready and self.visible else 'disabled')
        self.download.configure(state='normal' if ready and selected else 'disabled')
        active = self.cancel_event and not self.cancel_event.is_set()
        self.cancel.configure(state='normal' if active else 'disabled')

    def select_visible(self, event=None):
        if self.app.ready and self.visible:
            self.listing.selection_set(self.listing.get_children())
        return 'break'

    def filter_items(self, event=None):
        self.listing.delete(*self.listing.get_children())
        self.visible = 0
        self._insert(self.items.values())

    def _insert(self, rows):
        fmt = self.format.get() if self.format.current() > 0 else None
        for row in rows:
            ext = row.name.rpartition('.')[2].upper()
            if fmt and ext != fmt and not (fmt == 'JPG' and ext == 'JPEG'):
                continue
            self.listing.insert('', 'end', iid=str(row.handle),
                                values=(row.name, row.captured, _size_text(row.size)),
                                tags=('stripe',) if self.visible % 2 else ())
            self.visible += 1
        self.update_controls()

    def append(self, rows):
        if self.cancel_event and not self.cancel_event.is_set():
            self.items.update((str(row.handle), row) for row in rows)
            self._insert(rows)

    def _start(self, text, operation, *args):
        self.cancel_event = threading.Event()
        self.app.submit(text, operation, *args, self.cancel_event)
        self.caption(self.status, text, fg=INK)
        self.update_controls()

    def refresh(self):
        if self.app.photo_window is self and self.app.ready:
            self.items.clear()
            self.filter_items()
            self._start('正在读取相机照片…', 'photos')

    def choose_folder(self):
        if self.app.photo_window is not self or not self.app.ready:
            return
        selected = tuple(self.items[key] for key in self.listing.selection())
        if not selected:
            return
        count = len(selected)
        title = Text(f'选择下载文件夹（{count} 张）', f'Choose download folder ({count} selected)')
        folder = filedialog.askdirectory(parent=self.top, title=self.tr(title), mustexist=True)
        # The native dialog runs a nested event loop. Its owning session may be gone.
        if folder and self.app.photo_window is self and self.app.ready:
            self._start(Text(f'正在下载 {count} 张照片…', f'Downloading photos ({count})…'),
                        'download', selected, Path(folder))

    def progress(self, text):
        if self.cancel_event and self.cancel_event.is_set():
            return False
        self.caption(self.status, text, fg=INK)
        return True

    def finish(self, text, issue):
        self.cancel_event = None
        if self.closing:
            self.dispose()
        else:
            self.caption(self.status, text, fg=RED if issue else INK)
            self.update_controls()

    def request_cancel(self):
        if self.cancel_event and not self.cancel_event.is_set():
            self.cancel_event.set()
            text = '正在取消，已下载的文件将保留…'
            self.caption(self.status, text, fg=INK)
            self.app.caption(self.app.status, text, fg=INK)
            self.update_controls()

    def close(self):
        if self.cancel_event:
            self.closing = True
            self.request_cancel()
        else:
            self.dispose()
            self.app.update_controls()

    def dispose(self):
        if self.cancel_event:
            self.cancel_event.set()
        self.app.photo_window = None
        self.top.destroy()


def run(connect):
    """Run on the main thread; the connector owns pairing and Wi-Fi cleanup."""
    ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    _Window(root, connect)
    root.mainloop()
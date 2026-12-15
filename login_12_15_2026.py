"""Game Center 2.0 — a local, single-computer Tkinter game hub.

Python 3.10+; standard library only. Existing gameapp.db databases are upgraded
in place. Legacy plain-text passwords are re-hashed after the first successful
login. No network connection or external service is required.
"""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import math
import os
import random
import secrets
import sqlite3
import time
import tkinter as tk
from datetime import datetime, date
from pathlib import Path
from tkinter import ttk, messagebox

APP_NAME = "Game Center"
DB_PATH = Path(__file__).with_name("gameapp.db")
PBKDF2_ROUNDS = 310_000

THEMES = {
    "dark": {"bg":"#101522", "panel":"#192235", "panel2":"#202d43", "fg":"#edf2ff", "muted":"#9eacc5", "accent":"#7c9cff", "accent2":"#57d6bd", "danger":"#ff6b7a", "entry":"#111a2b"},
    "light": {"bg":"#f2f5fb", "panel":"#ffffff", "panel2":"#e8edf7", "fg":"#172238", "muted":"#64728b", "accent":"#4268df", "accent2":"#168f7c", "danger":"#d94359", "entry":"#ffffff"},
}


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> tuple[bool, bool]:
    """Return (valid, needs_upgrade). Supports the old plain-text format."""
    if not stored.startswith("pbkdf2_sha256$"):
        return hmac.compare_digest(password, stored), True
    try:
        _, rounds, salt_hex, digest_hex = stored.split("$", 3)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds)).hex()
        return hmac.compare_digest(actual, digest_hex), False
    except (ValueError, TypeError):
        return False, False


class Database:
    def __init__(self, path: Path = DB_PATH):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.setup()

    def setup(self):
        c = self.conn
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY COLLATE NOCASE,
            password TEXT NOT NULL,
            theme TEXT NOT NULL DEFAULT 'dark',
            created_at TEXT NOT NULL,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            last_attempt TEXT,
            display_name TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS scores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            game TEXT NOT NULL,
            score INTEGER NOT NULL,
            date TEXT NOT NULL,
            FOREIGN KEY(username) REFERENCES users(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS todos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            task TEXT NOT NULL,
            completed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY(username) REFERENCES users(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT 'Quick note',
            content TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(username) REFERENCES users(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS achievements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            achievement TEXT NOT NULL,
            earned_at TEXT NOT NULL,
            UNIQUE(username, achievement),
            FOREIGN KEY(username) REFERENCES users(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS settings (
            username TEXT PRIMARY KEY,
            sound_enabled INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY(username) REFERENCES users(username) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_scores_user_date ON scores(username, date DESC);
        CREATE INDEX IF NOT EXISTS idx_todos_user ON todos(username, completed);
        """)
        # Keep existing data when updating the database.
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
        for name, declaration in {
            "display_name": "TEXT NOT NULL DEFAULT ''", "bio": "TEXT NOT NULL DEFAULT ''",
            "failed_attempts": "INTEGER NOT NULL DEFAULT 0", "last_attempt": "TEXT",
            "theme": "TEXT NOT NULL DEFAULT 'dark'", "created_at": "TEXT",
        }.items():
            if name not in cols:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {declaration}")
                                                 
        ncols = {r[1] for r in c.execute("PRAGMA table_info(notes)")}
        if "title" not in ncols:
            c.execute("ALTER TABLE notes ADD COLUMN title TEXT NOT NULL DEFAULT 'Quick note'")
        c.commit()

    def close(self):
        self.conn.close()

    def execute(self, sql, params=()):
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur

    def save_score(self, user, game, score):
        self.execute("INSERT INTO scores(username,game,score,date) VALUES(?,?,?,?)", (user, game, int(score), datetime.now().isoformat(timespec="seconds")))
        total = self.conn.execute("SELECT COUNT(*) FROM scores WHERE username=?", (user,)).fetchone()[0]
        earned = {r[0] for r in self.conn.execute("SELECT achievement FROM achievements WHERE username=?", (user,))}
        if total == 1 and "First game played" not in earned:
            self.execute("INSERT INTO achievements(username,achievement,earned_at) VALUES(?,?,?)", (user, "First game played", datetime.now().isoformat(timespec="seconds")))
        if total >= 10 and "10 games played" not in earned:
            self.execute("INSERT INTO achievements(username,achievement,earned_at) VALUES(?,?,?)", (user, "10 games played", datetime.now().isoformat(timespec="seconds")))


class GameCenter:
    def __init__(self):
        self.db = Database()
        self.user = None
        self.theme_name = "dark"
        self.colors = THEMES[self.theme_name]
        self.after_ids = set()
        self.root = tk.Tk()
        self.root.title("Game Center 2.0")
        self.root.geometry("1120x760")
        self.root.minsize(900, 620)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.style = ttk.Style(self.root)
        try: self.style.theme_use("clam")
        except tk.TclError: pass
        self.configure_style()
        self.container = ttk.Frame(self.root, style="App.TFrame")
        self.container.pack(fill="both", expand=True)
        self.show_login()

                                                   
    def configure_style(self):
        c = self.colors
        self.root.configure(bg=c["bg"])
        self.style.configure("App.TFrame", background=c["bg"])
        self.style.configure("Panel.TFrame", background=c["panel"])
        self.style.configure("Panel2.TFrame", background=c["panel2"])
        self.style.configure("TLabel", background=c["bg"], foreground=c["fg"], font=("Segoe UI", 10))
        self.style.configure("Muted.TLabel", background=c["bg"], foreground=c["muted"])
        self.style.configure("Title.TLabel", background=c["bg"], foreground=c["fg"], font=("Segoe UI", 26, "bold"))
        self.style.configure("Sub.TLabel", background=c["bg"], foreground=c["muted"], font=("Segoe UI", 11))
        self.style.configure("Panel.TLabel", background=c["panel"], foreground=c["fg"])
        self.style.configure("PanelTitle.TLabel", background=c["panel"], foreground=c["fg"], font=("Segoe UI", 14, "bold"))
        self.style.configure("TButton", font=("Segoe UI", 10, "bold"), padding=(13, 9), background=c["panel2"], foreground=c["fg"], borderwidth=0)
        self.style.map("TButton", background=[("active", c["accent"]), ("disabled", c["panel2"])], foreground=[("active", "#ffffff")])
        self.style.configure("Accent.TButton", background=c["accent"], foreground="#ffffff")
        self.style.map("Accent.TButton", background=[("active", c["accent2"])])
        self.style.configure("Danger.TButton", background=c["danger"], foreground="#ffffff")
        self.style.configure("TEntry", fieldbackground=c["entry"], foreground=c["fg"], insertcolor=c["fg"], padding=9)
        self.style.configure("TNotebook", background=c["bg"], borderwidth=0)
        self.style.configure("TNotebook.Tab", padding=(15, 9), background=c["panel2"], foreground=c["fg"])
        self.style.configure("Treeview", background=c["panel"], fieldbackground=c["panel"], foreground=c["fg"], rowheight=30)
        self.style.configure("Treeview.Heading", background=c["panel2"], foreground=c["fg"], font=("Segoe UI", 10, "bold"))
        self.style.configure("TProgressbar", troughcolor=c["panel2"], background=c["accent"])

    def clear(self):
        for child in self.container.winfo_children(): child.destroy()

    def page_header(self, parent, title, subtitle=""):
        ttk.Label(parent, text=title, style="Title.TLabel").pack(anchor="w", pady=(0, 4))
        if subtitle: ttk.Label(parent, text=subtitle, style="Sub.TLabel").pack(anchor="w", pady=(0, 18))

    def panel(self, parent, title=None, **pack):
        box = ttk.Frame(parent, style="Panel.TFrame", padding=18)
        box.pack(fill="x", pady=8, **pack)
        if title: ttk.Label(box, text=title, style="PanelTitle.TLabel").pack(anchor="w", pady=(0, 12))
        return box

    def show_login(self):
        self.user = None
        self.clear()
        outer = ttk.Frame(self.container, style="App.TFrame", padding=35)
        outer.place(relx=.5, rely=.5, anchor="center", width=490)
        ttk.Label(outer, text="GAME CENTER", style="Title.TLabel").pack(pady=(5, 3))
        ttk.Label(outer, text="A little competition. A lot of fun.", style="Sub.TLabel").pack(pady=(0, 25))
        card = self.panel(outer, "Welcome back")
        ttk.Label(card, text="Username", style="Panel.TLabel").pack(anchor="w")
        self.login_user = ttk.Entry(card); self.login_user.pack(fill="x", pady=(4, 12))
        ttk.Label(card, text="Password", style="Panel.TLabel").pack(anchor="w")
        row = ttk.Frame(card, style="Panel.TFrame"); row.pack(fill="x", pady=(4, 14))
        self.login_pass = ttk.Entry(row, show="•"); self.login_pass.pack(side="left", fill="x", expand=True)
        self.show_pass_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Show", variable=self.show_pass_var, command=lambda: self.login_pass.configure(show="" if self.show_pass_var.get() else "•")).pack(side="right", padx=(8,0))
        ttk.Button(card, text="Sign in", style="Accent.TButton", command=self.login).pack(fill="x", pady=(0, 10))
        ttk.Button(card, text="Create a new account", command=self.show_signup).pack(fill="x")
        self.login_pass.bind("<Return>", lambda e: self.login()); self.login_user.bind("<Return>", lambda e: self.login_pass.focus_set())
        self.login_user.focus_set()
        ttk.Label(outer, text="Your account and scores stay on this computer.", style="Sub.TLabel").pack(pady=16)

    def show_signup(self):
        self.clear()
        outer = ttk.Frame(self.container, padding=35, style="App.TFrame"); outer.place(relx=.5, rely=.5, anchor="center", width=500)
        self.page_header(outer, "Create account", "Choose a username and a strong password.")
        card = self.panel(outer, "Account details")
        fields = []
        for label in ("Username", "Display name (optional)", "Password", "Confirm password"):
            ttk.Label(card, text=label, style="Panel.TLabel").pack(anchor="w")
            e = ttk.Entry(card, show="•" if label.startswith("Password") or label.startswith("Confirm") else "")
            e.pack(fill="x", pady=(4, 10)); fields.append(e)
        self.signup_user, self.signup_display, self.signup_pass, self.signup_confirm = fields
        ttk.Button(card, text="Create account", style="Accent.TButton", command=self.create_account).pack(fill="x", pady=(4,8))
        ttk.Button(card, text="Back to sign in", command=self.show_login).pack(fill="x")
        self.signup_user.focus_set()

    def login(self):
        username = self.login_user.get().strip()
        password = self.login_pass.get()
        if not username or not password:
            messagebox.showwarning("Missing details", "Enter both your username and password."); return
        row = self.db.conn.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", (username,)).fetchone()
        if not row:
            messagebox.showerror("Sign in failed", "The username or password is incorrect."); return
        last = row["last_attempt"]
        if row["failed_attempts"] >= 5 and last:
            try: locked = (datetime.now() - datetime.fromisoformat(last)).total_seconds() < 300
            except ValueError: locked = False
            if locked:
                messagebox.showerror("Please wait", "Too many attempts. Try again in a few minutes."); return
        valid, legacy = verify_password(password, row["password"])
        if not valid:
            self.db.execute("UPDATE users SET failed_attempts=failed_attempts+1,last_attempt=? WHERE username=?", (datetime.now().isoformat(timespec="seconds"), username))
            messagebox.showerror("Sign in failed", "The username or password is incorrect."); return
        if legacy:
            self.db.execute("UPDATE users SET password=? WHERE username=?", (password_hash(password), username))
        self.db.execute("UPDATE users SET failed_attempts=0,last_attempt=NULL WHERE username=?", (username,))
        self.user = row["username"]
        self.theme_name = row["theme"] if row["theme"] in THEMES else "dark"
        self.colors = THEMES[self.theme_name]; self.configure_style(); self.show_dashboard()

    def create_account(self):
        username = self.signup_user.get().strip()
        display = self.signup_display.get().strip() or username
        password, confirm = self.signup_pass.get(), self.signup_confirm.get()
        if not 3 <= len(username) <= 24 or not username.replace("_", "").replace("-", "").isalnum():
            messagebox.showwarning("Invalid username", "Use 3–24 letters, numbers, underscores, or hyphens."); return
        if len(password) < 10:
            messagebox.showwarning("Password too short", "Use at least 10 characters."); return
        if password != confirm:
            messagebox.showwarning("Passwords do not match", "Check the confirmation field."); return
        try:
            self.db.execute("INSERT INTO users(username,password,theme,created_at,display_name) VALUES(?,?,?,?,?)", (username, password_hash(password), "dark", datetime.now().isoformat(timespec="seconds"), display))
            self.db.execute("INSERT INTO settings(username) VALUES(?)", (username,))
        except sqlite3.IntegrityError:
            messagebox.showerror("Username unavailable", "That username is already in use."); return
        messagebox.showinfo("Account created", "Your account is ready. Sign in to continue.")
        self.show_login()

    def logout(self):
        self.cancel_callbacks(); self.show_login()

    def set_theme(self, theme):
        if theme not in THEMES: return
        self.theme_name = theme; self.colors = THEMES[theme]
        self.db.execute("UPDATE users SET theme=? WHERE username=?", (theme, self.user))
        self.configure_style()
                                                        
        self.show_settings()

                                      
    def shell(self, title, subtitle=""):
        self.clear()
        root = ttk.Frame(self.container, style="App.TFrame", padding=28); root.pack(fill="both", expand=True)
        top = ttk.Frame(root, style="App.TFrame"); top.pack(fill="x", pady=(0,20))
        brand = ttk.Frame(top, style="App.TFrame"); brand.pack(side="left")
        ttk.Label(brand, text="GAME CENTER", font=("Segoe UI", 12, "bold"), foreground=self.colors["accent"], background=self.colors["bg"]).pack(anchor="w")
        ttk.Label(brand, text=f"{title}  /  {subtitle}" if subtitle else title, style="Title.TLabel").pack(anchor="w")
        ttk.Label(top, text=self.user, style="Sub.TLabel").pack(side="right", padx=8)
        body = ttk.Frame(root, style="App.TFrame"); body.pack(fill="both", expand=True)
        nav = ttk.Frame(body, style="Panel.TFrame", padding=10); nav.pack(side="left", fill="y", padx=(0,20))
        for label, fn in [("⌂  Dashboard", self.show_dashboard),("▦  Games",self.show_games),("✦  Utilities",self.show_utilities),("▤  Statistics",self.show_stats),("⚙  Settings",self.show_settings)]:
            ttk.Button(nav, text=label, command=fn, width=19).pack(fill="x", pady=4)
        ttk.Separator(nav).pack(fill="x", pady=12)
        ttk.Button(nav, text="Sign out", command=self.logout).pack(fill="x")
        content = ttk.Frame(body, style="App.TFrame"); content.pack(side="left", fill="both", expand=True)
        return content

    def show_dashboard(self):
        content = self.shell("Dashboard", "Your hub")
        name = self.db.conn.execute("SELECT display_name FROM users WHERE username=?", (self.user,)).fetchone()[0] or self.user
        self.page_header(content, f"Hey, {name}.", "Ready for another round?")
        row = ttk.Frame(content, style="App.TFrame"); row.pack(fill="x")
        total = self.db.conn.execute("SELECT COUNT(*) FROM scores WHERE username=?",(self.user,)).fetchone()[0]
        games = self.db.conn.execute("SELECT COUNT(DISTINCT game) FROM scores WHERE username=?",(self.user,)).fetchone()[0]
        best = self.db.conn.execute("SELECT MAX(score) FROM scores WHERE username=?",(self.user,)).fetchone()[0] or 0
        for title, value, sub in [("Games played",total,"All-time sessions"),("Games tried",games,"Different game types"),("Top score",best,"Best saved result")]:
            card = ttk.Frame(row, style="Panel.TFrame", padding=18); card.pack(side="left", fill="both", expand=True, padx=(0,10))
            ttk.Label(card,text=title,style="Panel.TLabel").pack(anchor="w")
            ttk.Label(card,text=str(value),font=("Segoe UI",25,"bold"),foreground=self.colors["accent"],background=self.colors["panel"]).pack(anchor="w",pady=4)
            ttk.Label(card,text=sub,foreground=self.colors["muted"],background=self.colors["panel"]).pack(anchor="w")
        quick = self.panel(content,"Jump back in")
        ttk.Label(quick,text="Pick a game, beat a personal best, or take a quick focus break.",style="Panel.TLabel").pack(anchor="w",pady=(0,10))
        ttk.Button(quick,text="Browse all games",style="Accent.TButton",command=self.show_games).pack(anchor="w")
        recent = self.panel(content,"Recent activity")
        rows = self.db.conn.execute("SELECT game,score,date FROM scores WHERE username=? ORDER BY rowid DESC LIMIT 6",(self.user,)).fetchall()
        if not rows: ttk.Label(recent,text="No scores yet. Your first game is waiting!",style="Panel.TLabel").pack(anchor="w")
        for r in rows: ttk.Label(recent,text=f"{r['game'].replace('_',' ').title()}   •   Score {r['score']}   •   {r['date'][:16]}",style="Panel.TLabel").pack(anchor="w",pady=3)

    GAME_CATALOG = [
        ("Memory Cards","Match pairs and build a streak.","memory", "start_memory"),
        ("Snake","Collect food and avoid the walls.","snake","start_snake"),
        ("Typing Sprint","Type as many words as possible.","typing","start_typing"),
        ("Math Rush","Solve as many questions as you can.","math_quiz","start_math"),
        ("Tic-Tac-Toe","Classic two-player strategy.","tictactoe","start_ttt"),
        ("2048","Combine tiles to reach 2048.","2048","start_2048"),
        ("Word Scramble","Unscramble words against the clock.","scramble","start_scramble"),
        ("Color Match","Choose the matching color name.","color_match","start_color"),
        ("Pattern Memory","Repeat a growing sequence.","pattern","start_pattern"),
        ("Reaction Test","Test your response time.","reaction","start_reaction"),
        ("Hangman","Guess the hidden word.","hangman","start_hangman"),
        ("Sliding Puzzle","Put the numbered tiles in order.","puzzle","start_puzzle"),
    ]

    def show_games(self):
        content = self.shell("Games", "12 ways to play")
        self.page_header(content,"Choose your game","Your progress is saved to your local profile.")
        canvas = tk.Canvas(content, bg=self.colors["bg"], highlightthickness=0)
        bar = ttk.Scrollbar(content,orient="vertical",command=canvas.yview)
        inner = ttk.Frame(canvas,style="App.TFrame")
        win = canvas.create_window((0,0),window=inner,anchor="nw")
        inner.bind("<Configure>",lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",lambda e: canvas.itemconfigure(win,width=e.width))
        canvas.configure(yscrollcommand=bar.set); canvas.pack(side="left",fill="both",expand=True); bar.pack(side="right",fill="y")
        for i,(name,desc,key,method) in enumerate(self.GAME_CATALOG):
            card=ttk.Frame(inner,style="Panel.TFrame",padding=15); card.grid(row=i//2,column=i%2,sticky="nsew",padx=6,pady=6)
            ttk.Label(card,text=name,style="PanelTitle.TLabel").pack(anchor="w")
            ttk.Label(card,text=desc,style="Panel.TLabel",wraplength=300).pack(anchor="w",pady=(5,12))
            ttk.Button(card,text="Play →",style="Accent.TButton",command=getattr(self,method)).pack(anchor="w")
        inner.columnconfigure(0,weight=1); inner.columnconfigure(1,weight=1)

    def show_stats(self):
        content=self.shell("Statistics","Your progress")
        self.page_header(content,"Your stats","Scores are recorded locally after each completed game.")
        rows=self.db.conn.execute("SELECT game,COUNT(*) played,MAX(score) best,AVG(score) average FROM scores WHERE username=? GROUP BY game ORDER BY played DESC",(self.user,)).fetchall()
        tree=ttk.Treeview(content,columns=("game","played","best","avg"),show="headings",height=12)
        for col,label in [("game","Game"),("played","Games played"),("best","Best score"),("avg","Average")]: tree.heading(col,text=label); tree.column(col,anchor="center",width=130)
        tree.column("game",width=220,anchor="w")
        tree.pack(fill="both",expand=True)
        for r in rows: tree.insert("","end",values=(r["game"].replace("_"," ").title(),r["played"],r["best"],f"{r['average']:.1f}"))
        ach=self.panel(content,"Achievements")
        a=self.db.conn.execute("SELECT achievement,earned_at FROM achievements WHERE username=? ORDER BY earned_at DESC",(self.user,)).fetchall()
        if not a: ttk.Label(ach,text="Achievements will appear here as you play.",style="Panel.TLabel").pack(anchor="w")
        for r in a: ttk.Label(ach,text=f"✦  {r['achievement']}  ·  {r['earned_at'][:10]}",style="Panel.TLabel").pack(anchor="w")

    def show_settings(self):
        content=self.shell("Settings","Account and appearance")
        self.page_header(content,"Settings","Manage your profile and local app preferences.")
        row=self.db.conn.execute("SELECT display_name,bio,theme FROM users WHERE username=?",(self.user,)).fetchone()
        card=self.panel(content,"Profile")
        ttk.Label(card,text="Display name",style="Panel.TLabel").pack(anchor="w")
        display=ttk.Entry(card); display.insert(0,row["display_name"] or self.user); display.pack(fill="x",pady=(4,10))
        ttk.Label(card,text="Bio",style="Panel.TLabel").pack(anchor="w")
        bio=ttk.Entry(card); bio.insert(0,row["bio"] or ""); bio.pack(fill="x",pady=(4,10))
        def save_profile():
            self.db.execute("UPDATE users SET display_name=?,bio=? WHERE username=?",(display.get().strip()[:40] or self.user,bio.get().strip()[:240],self.user)); messagebox.showinfo("Saved","Profile updated.")
        ttk.Button(card,text="Save profile",style="Accent.TButton",command=save_profile).pack(anchor="w")
        theme=self.panel(content,"Appearance")
        ttk.Label(theme,text="Color theme",style="Panel.TLabel").pack(anchor="w")
        choices=ttk.Frame(theme,style="Panel.TFrame"); choices.pack(anchor="w",pady=8)
        ttk.Button(choices,text="Dark",command=lambda:self.set_theme("dark")).pack(side="left",padx=(0,8))
        ttk.Button(choices,text="Light",command=lambda:self.set_theme("light")).pack(side="left")
        security=self.panel(content,"Security")
        ttk.Button(security,text="Change password",command=self.change_password).pack(anchor="w")
        ttk.Button(security,text="Delete account and local data",style="Danger.TButton",command=self.delete_account).pack(anchor="w",pady=(10,0))

    def change_password(self):
        win=self.dialog("Change password",380,300)
        fields=[]
        for label in ("Current password","New password","Confirm new password"):
            ttk.Label(win,text=label).pack(anchor="w",pady=(8,2)); e=ttk.Entry(win,show="•");e.pack(fill="x");fields.append(e)
        def save():
            old,new,confirm=[e.get() for e in fields]
            row=self.db.conn.execute("SELECT password FROM users WHERE username=?",(self.user,)).fetchone()
            if not verify_password(old,row[0])[0]: messagebox.showerror("Error","Current password is incorrect.",parent=win);return
            if len(new)<10 or new!=confirm: messagebox.showerror("Error","New passwords must match and be at least 10 characters.",parent=win);return
            self.db.execute("UPDATE users SET password=? WHERE username=?",(password_hash(new),self.user));win.destroy();messagebox.showinfo("Updated","Password changed.")
        ttk.Button(win,text="Update password",style="Accent.TButton",command=save).pack(fill="x",pady=15)

    def delete_account(self):
        win=self.dialog("Delete account",380,220)
        ttk.Label(win,text="Enter your password to permanently delete this local account and its data.",wraplength=330).pack(pady=10)
        e=ttk.Entry(win,show="•");e.pack(fill="x",pady=5)
        def delete():
            row=self.db.conn.execute("SELECT password FROM users WHERE username=?",(self.user,)).fetchone()
            if not verify_password(e.get(),row[0])[0]: messagebox.showerror("Error","Incorrect password.",parent=win);return
            if messagebox.askyesno("Final confirmation","Delete this account, scores, notes and tasks? This cannot be undone.",parent=win):
                for table in ("scores", "todos", "notes", "achievements", "settings", "profiles"):
                    try:self.db.execute(f"DELETE FROM {table} WHERE username=?",(self.user,))
                    except sqlite3.OperationalError:pass
                self.db.execute("DELETE FROM users WHERE username=?",(self.user,));win.destroy();self.logout()
        ttk.Button(win,text="Delete permanently",style="Danger.TButton",command=delete).pack(fill="x",pady=12)

                                     
    def show_utilities(self):
        content=self.shell("Utilities","Tools for your day")
        self.page_header(content,"Utilities","Small tools, saved to this account.")
        tabs=ttk.Notebook(content);tabs.pack(fill="both",expand=True)
        calc=ttk.Frame(tabs,padding=18); todo=ttk.Frame(tabs,padding=18); notes=ttk.Frame(tabs,padding=18); focus=ttk.Frame(tabs,padding=18)
        for f,n in [(calc,"Calculator"),(todo,"Tasks"),(notes,"Notes"),(focus,"Focus timer")]:tabs.add(f,text=n)
        self.build_calculator(calc);self.build_todos(todo);self.build_notes(notes);self.build_timer(focus)

    def build_calculator(self,parent):
        ttk.Label(parent,text="Safe calculator",font=("Segoe UI",16,"bold")).pack(anchor="w",pady=(0,10))
        self.calc_var=tk.StringVar();entry=ttk.Entry(parent,textvariable=self.calc_var,font=("Segoe UI",20),justify="right");entry.pack(fill="x",pady=5)
        grid=ttk.Frame(parent);grid.pack(pady=10)
        keys=["7","8","9","÷","4","5","6","×","1","2","3","−","0",".","C","+","(",")","⌫","="]
        for i,k in enumerate(keys):ttk.Button(grid,text=k,width=7,command=lambda x=k:self.calc_press(x)).grid(row=i//4,column=i%4,padx=3,pady=3)
        entry.bind("<Return>",lambda e:self.calc_press("="))

    def calc_press(self,key):
        s=self.calc_var.get()
        if key=="C":self.calc_var.set("");return
        if key=="⌫":self.calc_var.set(s[:-1]);return
        if key=="=":
            try:self.calc_var.set(str(self.safe_calculate(s)))
            except Exception:self.calc_var.set("Invalid expression")
            return
        self.calc_var.set(s+{"÷":"/","×":"*","−":"-"}.get(key,key))

    def safe_calculate(self,expression):
        if len(expression)>100:raise ValueError("Too long")
        node=ast.parse(expression,mode="eval")
        def visit(n):
            if isinstance(n,ast.Expression):return visit(n.body)
            if isinstance(n,ast.Constant) and type(n.value) in (int,float):return n.value
            if isinstance(n,ast.BinOp) and type(n.op) in (ast.Add,ast.Sub,ast.Mult,ast.Div,ast.Pow,ast.Mod):
                a,b=visit(n.left),visit(n.right)
                if isinstance(n.op,ast.Pow) and abs(b)>10:raise ValueError("Exponent too large")
                result={ast.Add:lambda:a+b,ast.Sub:lambda:a-b,ast.Mult:lambda:a*b,ast.Div:lambda:a/b,ast.Pow:lambda:a**b,ast.Mod:lambda:a%b}[type(n.op)]()
                if not math.isfinite(result) or abs(result)>1e100:raise ValueError("Out of range")
                return result
            if isinstance(n,ast.UnaryOp) and type(n.op) in (ast.UAdd,ast.USub):return visit(n.operand)*(1 if isinstance(n.op,ast.UAdd) else -1)
            raise ValueError("Unsupported")
        result=visit(node)
        return int(result) if isinstance(result,float) and result.is_integer() else round(result,8) if isinstance(result,float) else result

    def build_todos(self,parent):
        top=ttk.Frame(parent);top.pack(fill="x")
        self.todo_var=tk.StringVar();e=ttk.Entry(top,textvariable=self.todo_var);e.pack(side="left",fill="x",expand=True);e.bind("<Return>",lambda ev:self.add_todo())
        ttk.Button(top,text="Add task",style="Accent.TButton",command=self.add_todo).pack(side="left",padx=8)
        self.todo_tree=ttk.Treeview(parent,columns=("status",),show="tree headings",height=12);self.todo_tree.heading("#0",text="Task");self.todo_tree.heading("status",text="Status");self.todo_tree.pack(fill="both",expand=True,pady=12)
        actions=ttk.Frame(parent);actions.pack(anchor="w")
        ttk.Button(actions,text="Toggle complete",command=self.toggle_todo).pack(side="left",padx=(0,6));ttk.Button(actions,text="Delete",command=self.delete_todo).pack(side="left")
        self.refresh_todos()

    def refresh_todos(self):
        if not hasattr(self,"todo_tree") or not self.todo_tree.winfo_exists():return
        self.todo_tree.delete(*self.todo_tree.get_children())
        for r in self.db.conn.execute("SELECT id,task,completed FROM todos WHERE username=? ORDER BY completed,id DESC",(self.user,)):
            self.todo_tree.insert("","end",iid=str(r["id"]),text=r["task"],values=("Done" if r["completed"] else "To do",))

    def add_todo(self):
        task=self.todo_var.get().strip()
        if not task:return
        self.db.execute("INSERT INTO todos(username,task,created_at) VALUES(?,?,?)",(self.user,task[:180],datetime.now().isoformat(timespec="seconds")));self.todo_var.set("");self.refresh_todos()

    def toggle_todo(self):
        sel=self.todo_tree.selection()
        if not sel:return
        self.db.execute("UPDATE todos SET completed=1-completed WHERE id=? AND username=?",(int(sel[0]),self.user));self.refresh_todos()

    def delete_todo(self):
        sel=self.todo_tree.selection()
        if sel:self.db.execute("DELETE FROM todos WHERE id=? AND username=?",(int(sel[0]),self.user));self.refresh_todos()

    def build_notes(self,parent):
        row=ttk.Frame(parent);row.pack(fill="x")
        ttk.Label(row,text="Title").pack(side="left");self.note_title=tk.StringVar(value="Quick note");ttk.Entry(row,textvariable=self.note_title).pack(side="left",fill="x",expand=True,padx=8)
        self.note_text=tk.Text(parent,height=14,wrap="word",relief="flat",padx=10,pady=10);self.note_text.pack(fill="both",expand=True,pady=10)
        saved=self.db.conn.execute("SELECT title,content FROM notes WHERE username=? ORDER BY updated_at DESC LIMIT 1",(self.user,)).fetchone()
        if saved:self.note_title.set(saved["title"]);self.note_text.insert("1.0",saved["content"])
        ttk.Button(parent,text="Save note",style="Accent.TButton",command=self.save_note).pack(anchor="w")

    def save_note(self):
        if not hasattr(self,"note_text") or not self.note_text.winfo_exists():return
        title=self.note_title.get().strip()[:80] or "Quick note";content=self.note_text.get("1.0","end-1c")
        existing=self.db.conn.execute("SELECT id FROM notes WHERE username=? ORDER BY updated_at DESC LIMIT 1",(self.user,)).fetchone()
        if existing:self.db.execute("UPDATE notes SET title=?,content=?,updated_at=? WHERE id=?",(title,content,datetime.now().isoformat(timespec="seconds"),existing[0]))
        else:self.db.execute("INSERT INTO notes(username,title,content,updated_at) VALUES(?,?,?,?)",(self.user,title,content,datetime.now().isoformat(timespec="seconds")))
        messagebox.showinfo("Saved","Note saved.")

    def build_timer(self,parent):
        ttk.Label(parent,text="Focus session",font=("Segoe UI",18,"bold")).pack(pady=(20,5))
        self.timer_label=ttk.Label(parent,text="25:00",font=("Segoe UI",42,"bold"));self.timer_label.pack(pady=12)
        self.timer_seconds=25*60;self.timer_running=False
        row=ttk.Frame(parent);row.pack()
        ttk.Button(row,text="Start",style="Accent.TButton",command=self.start_timer).pack(side="left",padx=5)
        ttk.Button(row,text="Pause",command=self.stop_timer).pack(side="left",padx=5)
        ttk.Button(row,text="Reset",command=self.reset_timer).pack(side="left",padx=5)

    def start_timer(self):
        if not self.timer_running:self.timer_running=True;self.tick_timer()
    def stop_timer(self):self.timer_running=False
    def reset_timer(self):self.timer_running=False;self.timer_seconds=1500;self.timer_label.config(text="25:00")
    def tick_timer(self):
        if not self.timer_running:return
        m,s=divmod(self.timer_seconds,60);self.timer_label.config(text=f"{m:02d}:{s:02d}")
        if self.timer_seconds<=0:self.timer_running=False;messagebox.showinfo("Focus complete","Nice work. Take a short break!");return
        self.timer_seconds-=1;self.schedule(1000,self.tick_timer)

    # Game window helpers
    def dialog(self,title,width=500,height=520):
        w=tk.Toplevel(self.root);w.title(title);w.geometry(f"{width}x{height}");w.configure(bg=self.colors["bg"]);w.transient(self.root);w.grab_set();w.protocol("WM_DELETE_WINDOW",w.destroy);return w

    def game_header(self,w,title,instruction):
        ttk.Label(w,text=title,font=("Segoe UI",20,"bold")).pack(pady=(18,4));ttk.Label(w,text=instruction,style="Sub.TLabel").pack(pady=(0,12))

    def save_game(self,key,score):
        self.db.save_score(self.user,key,score)

    def schedule(self,ms,fn):
        holder={}
        def run():
            self.after_ids.discard(holder.get("id"))
            try:fn()
            except tk.TclError:pass
        holder["id"]=self.root.after(ms,run);self.after_ids.add(holder["id"]);return holder["id"]

    def cancel_callbacks(self):
        for aid in list(self.after_ids):
            try:self.root.after_cancel(aid)
            except tk.TclError:pass
        self.after_ids.clear()

                                        
    def start_memory(self):
        w=self.dialog("Memory Cards",560,620);self.game_header(w,"Memory Cards","Find all matching pairs in as few moves as possible.")
        symbols=["★","◆","●","▲","♫","☀","☂","✿","☘","☯"]*2;random.shuffle(symbols)
        state={"open":[],"matched":set(),"moves":0,"busy":False,"done":False}
        info=ttk.Label(w,text="Moves: 0   •   Matches: 0/10",font=("Segoe UI",12,"bold"));info.pack(pady=8)
        grid=ttk.Frame(w);grid.pack(pady=12)
        buttons=[]
        def update_info():info.config(text=f"Moves: {state['moves']}   •   Matches: {len(state['matched'])//2}/10")
        def click(i):
            if state["busy"] or state["done"] or i in state["matched"] or i in state["open"]:return
            buttons[i].config(text=symbols[i],state="disabled");state["open"].append(i)
            if len(state["open"])==2:
                state["moves"]+=1;update_info();a,b=state["open"]
                if symbols[a]==symbols[b]:state["matched"].update((a,b));state["open"].clear();buttons[a].config(state="disabled");buttons[b].config(state="disabled");update_info()
                else:
                    state["busy"]=True
                    def hide():
                        for j in (a,b):buttons[j].config(text="?",state="normal")
                        state["open"].clear();state["busy"]=False
                    self.schedule(750,hide)
                if len(state["matched"])==20:
                    state["done"]=True;self.save_game("memory",max(0,1000-state["moves"]))
                    messagebox.showinfo("Completed",f"All pairs found in {state['moves']} moves!",parent=w)
        for i in range(20):
            b=ttk.Button(grid,text="?",width=8,command=lambda n=i:click(n));b.grid(row=i//5,column=i%5,padx=5,pady=5,ipady=10);buttons.append(b)
        ttk.Button(w,text="New round",command=lambda:(w.destroy(),self.start_memory())).pack(pady=12)

                                 
    def start_snake(self):
        w=self.dialog("Snake",500,590);self.game_header(w,"Snake","Use arrow keys or WASD. Avoid the edges and your own tail.")
        canvas=tk.Canvas(w,width=420,height=420,bg="#0c1420",highlightthickness=0);canvas.pack(pady=8)
        label=ttk.Label(w,text="Score: 0   •   Press Start",font=("Segoe UI",12,"bold"));label.pack()
        state={"snake":[(20,20),(19,20),(18,20)],"dir":(1,0),"next":(1,0),"food":(28,20),"score":0,"active":False,"job":None}
        def draw():
            canvas.delete("all");fx,fy=state["food"];canvas.create_oval(fx*10,fy*10,fx*10+10,fy*10+10,fill="#ff647c",outline="")
            for j,(x,y) in enumerate(state["snake"]):canvas.create_rectangle(x*10,y*10,x*10+9,y*10+9,fill="#7c9cff" if j==0 else "#4bc6a9",outline="")
        def end():
            state["active"]=False;self.save_game("snake",state["score"]);label.config(text=f"Game over — score: {state['score']}")
        def tick():
            if not state["active"]:return
            state["dir"]=state["next"];x,y=state["snake"][0];dx,dy=state["dir"];head=(x+dx,y+dy)
            eating=head==state["food"];body=state["snake"] if eating else state["snake"][:-1]
            if not(0<=head[0]<42 and 0<=head[1]<42) or head in body:end();return
            state["snake"].insert(0,head)
            if eating:
                state["score"]+=1;spots=[(x,y) for x in range(42) for y in range(42) if (x,y) not in state["snake"]];state["food"]=random.choice(spots) if spots else (-1,-1)
            else:state["snake"].pop()
            label.config(text=f"Score: {state['score']}");draw();state["job"]=w.after(max(55,125-state["score"]*2),tick)
        def turn(d):
            if d!=( -state["dir"][0],-state["dir"][1]):state["next"]=d
        w.bind("<Left>",lambda e:turn((-1,0)));w.bind("<Right>",lambda e:turn((1,0)));w.bind("<Up>",lambda e:turn((0,-1)));w.bind("<Down>",lambda e:turn((0,1)))
        for key,d in [("a",(-1,0)),("d",(1,0)),("w",(0,-1)),("s",(0,1))]:w.bind(key,lambda e,v=d:turn(v))
        def start():
            state.update(snake=[(20,20),(19,20),(18,20)],dir=(1,0),next=(1,0),food=(random.randrange(42),random.randrange(42)),score=0,active=True);draw();tick();w.focus_set()
        ttk.Button(w,text="Start / Restart",style="Accent.TButton",command=start).pack(pady=10);draw()

                                         
    def start_typing(self):
        w=self.dialog("Typing Sprint",520,420);self.game_header(w,"Typing Sprint","Type the displayed words. You have 60 seconds.")
        words="python keyboard galaxy adventure puzzle memory velocity curious brilliant computer creative function variable".split();state={"active":False,"time":60,"score":0,"word":""}
        word=ttk.Label(w,text="Press Start",font=("Segoe UI",26,"bold"));word.pack(pady=15)
        score=ttk.Label(w,text="Words: 0   •   Time: 60",font=("Segoe UI",12));score.pack(pady=8)
        entry=ttk.Entry(w,font=("Segoe UI",15),justify="center");entry.pack(fill="x",padx=35,pady=10)
        def next_word():state["word"]=random.choice(words);word.config(text=state["word"]);entry.delete(0,"end")
        def submit(event=None):
            if state["active"] and entry.get().strip().lower()==state["word"]:state["score"]+=1;score.config(text=f"Words: {state['score']}   •   Time: {state['time']}")
            if state["active"]:next_word()
        entry.bind("<Return>",submit)
        def tick():
            if not state["active"]:return
            state["time"]-=1;score.config(text=f"Words: {state['score']}   •   Time: {state['time']}")
            if state["time"]<=0:state["active"]=False;self.save_game("typing",state["score"]);word.config(text="Time!  Round complete.");messagebox.showinfo("Finished",f"Correct words: {state['score']}",parent=w)
            else:self.schedule(1000,tick)
        def start():state.update(active=True,time=60,score=0);score.config(text="Words: 0   •   Time: 60");next_word();entry.focus_set();tick()
        ttk.Button(w,text="Start 60-second round",style="Accent.TButton",command=start).pack(pady=12)

                                     
    def start_math(self):
        w=self.dialog("Math Rush",460,460);self.game_header(w,"Math Rush","Solve as many questions as possible in 60 seconds.")
        state={"active":False,"time":60,"score":0,"answer":0};q=ttk.Label(w,text="Ready?",font=("Segoe UI",27,"bold"));q.pack(pady=20)
        info=ttk.Label(w,text="Score: 0   •   Time: 60");info.pack(pady=5);entry=ttk.Entry(w,font=("Segoe UI",16),justify="center");entry.pack(pady=10)
        def nextq():
            a,b=random.randint(2,20),random.randint(2,15);op=random.choice(["+","−","×"]);state["answer"]={"+":a+b,"−":a-b,"×":a*b}[op];q.config(text=f"{a} {op} {b} = ?");entry.delete(0,"end")
        def submit(event=None):
            if state["active"]:
                try:correct=int(entry.get())==state["answer"]
                except ValueError:correct=False
                if correct:state["score"]+=1
                info.config(text=f"Score: {state['score']}   •   Time: {state['time']}");nextq()
        entry.bind("<Return>",submit)
        def tick():
            if not state["active"]:return
            state["time"]-=1;info.config(text=f"Score: {state['score']}   •   Time: {state['time']}")
            if state["time"]<=0:state["active"]=False;self.save_game("math_quiz",state["score"]);messagebox.showinfo("Finished",f"Correct answers: {state['score']}",parent=w)
            else:self.schedule(1000,tick)
        def start():state.update(active=True,time=60,score=0);nextq();entry.focus_set();tick()
        ttk.Button(w,text="Start",style="Accent.TButton",command=start).pack(pady=12)

                                       
    def start_ttt(self):
        w=self.dialog("Tic-Tac-Toe",420,510);self.game_header(w,"Tic-Tac-Toe","Two players take turns. Get three in a row.")
        board=[""]*9;turn={"v":"X","done":False};buttons=[];status=ttk.Label(w,text="X's turn",font=("Segoe UI",13,"bold"));status.pack(pady=10)
        wins=((0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6))
        def reset():
            board[:]=[""]*9;turn.update(v="X",done=False);status.config(text="X's turn")
            for b in buttons:b.config(text="",state="normal")
        def move(i):
            if turn["done"] or board[i]:return
            board[i]=turn["v"];buttons[i].config(text=turn["v"],state="disabled")
            if any(all(board[j]==turn["v"] for j in line) for line in wins):turn["done"]=True;status.config(text=f"{turn['v']} wins!");self.save_game("tictactoe",1 if turn["v"]=="X" else 0)
            elif all(board):turn["done"]=True;status.config(text="It's a draw!");self.save_game("tictactoe",0)
            else:turn["v"]="O" if turn["v"]=="X" else "X";status.config(text=f"{turn['v']}'s turn")
        grid=ttk.Frame(w);grid.pack(pady=12)
        for i in range(9):b=ttk.Button(grid,text="",width=7,command=lambda n=i:move(n));b.grid(row=i//3,column=i%3,padx=5,pady=5,ipady=14);buttons.append(b)
        ttk.Button(w,text="New game",command=reset).pack(pady=12)

                                
    def start_2048(self):
        w=self.dialog("2048",470,570);self.game_header(w,"2048","Use arrow keys or WASD to combine matching tiles.")
        board=[[0]*4 for _ in range(4)];state={"over":False,"score":0,"saved":False}
        score=ttk.Label(w,text="Score: 0",font=("Segoe UI",13,"bold"));score.pack(pady=6)
        grid=ttk.Frame(w);grid.pack(pady=12);cells=[]
        for r in range(4):
            row=[]
            for c in range(4):
                lab=tk.Label(grid,text="",width=5,height=2,font=("Segoe UI",20,"bold"),bg=self.colors["panel2"],fg=self.colors["fg"]);lab.grid(row=r,column=c,padx=4,pady=4);row.append(lab)
            cells.append(row)
        def spawn():
            empty=[(r,c) for r in range(4) for c in range(4) if board[r][c]==0]
            if empty:r,c=random.choice(empty);board[r][c]=4 if random.random()<.1 else 2
        def render():
            for r in range(4):
                for c in range(4):
                    v=board[r][c];cells[r][c].config(text=str(v) if v else "",bg=("#e8edf7" if not v else {2:"#d9e4ff",4:"#bdd0ff",8:"#8eafff",16:"#668ff4",32:"#4d75dc",64:"#3457b5",128:"#e8c86c",256:"#e2b64c",512:"#dba32d",1024:"#d88b35",2048:"#c86b46"}.get(v,"#8d5f9e")),fg="#182238" if v<8 else "#ffffff")
            score.config(text=f"Score: {state['score']}")
        def compress(row):
            vals=[x for x in row if x];out=[];gain=0;i=0
            while i<len(vals):
                if i+1<len(vals) and vals[i]==vals[i+1]:out.append(vals[i]*2);gain+=vals[i]*2;i+=2
                else:out.append(vals[i]);i+=1
            return out+[0]*(4-len(out)),gain
        def move(direction):
            if state["over"]:return
            old=[r[:] for r in board];gain=0
            for i in range(4):
                if direction in ("left","right"):
                    line=board[i][:];rev=direction=="right"
                    if rev:line.reverse()
                    line,g=compress(line)
                    if rev:line.reverse()
                    board[i]=line;gain+=g
                else:
                    line=[board[r][i] for r in range(4)];rev=direction=="down"
                    if rev:line.reverse()
                    line,g=compress(line)
                    if rev:line.reverse()
                    for r in range(4):board[r][i]=line[r]
                    gain+=g
            if board!=old:
                state["score"]+=gain;spawn();render()
                if not any(0 in row for row in board) and not any((r<3 and board[r][c]==board[r+1][c]) or (c<3 and board[r][c]==board[r][c+1]) for r in range(4) for c in range(4)):
                    state["over"]=True;self.save_game("2048",state["score"]);messagebox.showinfo("Game over",f"Final score: {state['score']}",parent=w)
        def key(e):
            k=e.keysym.lower();mapping={"left":"left","a":"left","right":"right","d":"right","up":"up","w":"up","down":"down","s":"down"}
            if k in mapping:move(mapping[k])
        w.bind("<Key>",key)
        def restart():
            for r in range(4):board[r]=[0]*4
            state.update(over=False,score=0);spawn();spawn();render();w.focus_set()
        ttk.Button(w,text="New game",command=restart).pack(pady=8);restart()

                                         
    def start_scramble(self):
        w=self.dialog("Word Scramble",460,450);self.game_header(w,"Word Scramble","Unscramble as many words as you can in one minute.")
        bank={"planet":"A world orbiting a star","keyboard":"An input device","library":"A place full of books","puzzle":"A problem to solve","journey":"A trip from one place to another","creative":"Good at making new things","triangle":"A shape with three sides","python":"A programming language"}
        state={"active":False,"time":60,"score":0,"word":""};scr=ttk.Label(w,text="Press Start",font=("Segoe UI",27,"bold"));scr.pack(pady=18);hint=ttk.Label(w,text="",wraplength=380);hint.pack(pady=6);info=ttk.Label(w,text="Score: 0  •  Time: 60");info.pack(pady=8);e=ttk.Entry(w,font=("Segoe UI",15),justify="center");e.pack(fill="x",padx=35,pady=10)
        def nextw():
            state["word"],hint_text=random.choice(list(bank.items()));chars=list(state["word"]);random.shuffle(chars)
            while "".join(chars)==state["word"]:random.shuffle(chars)
            scr.config(text=" ".join(chars));hint.config(text="Hint: "+hint_text);e.delete(0,"end")
        def submit(ev=None):
            if state["active"] and e.get().strip().lower()==state["word"]:state["score"]+=1;info.config(text=f"Score: {state['score']}  •  Time: {state['time']}")
            if state["active"]:nextw()
        e.bind("<Return>",submit)
        def tick():
            if not state["active"]:return
            state["time"]-=1;info.config(text=f"Score: {state['score']}  •  Time: {state['time']}")
            if state["time"]<=0:state["active"]=False;self.save_game("scramble",state["score"]);messagebox.showinfo("Finished",f"Words solved: {state['score']}",parent=w)
            else:self.schedule(1000,tick)
        def start():state.update(active=True,time=60,score=0);nextw();e.focus_set();tick()
        ttk.Button(w,text="Start",style="Accent.TButton",command=start).pack(pady=10)

                                       
    def start_color(self):
        w=self.dialog("Color Match",480,500);self.game_header(w,"Color Match","Choose the color named by the word, not the ink color.")
        colors={"Red":"#e74c3c","Blue":"#2878d0","Green":"#20a477","Yellow":"#e5bd28","Purple":"#9863c7","Orange":"#e58b28"};state={"active":False,"time":45,"score":0,"answer":""}
        word=ttk.Label(w,text="Press Start",font=("Segoe UI",30,"bold"));word.pack(pady=20);info=ttk.Label(w,text="Score: 0  •  Time: 45");info.pack(pady=8);grid=ttk.Frame(w);grid.pack(pady=10)
        def nextq():
            state["answer"]=random.choice(list(colors));ink=random.choice(list(colors.values()));word.config(text=state["answer"],foreground=ink)
        def choose(name):
            if state["active"]:
                if name==state["answer"]:state["score"]+=1
                nextq();info.config(text=f"Score: {state['score']}  •  Time: {state['time']}")
        for i,(name,col) in enumerate(colors.items()):tk.Button(grid,text=name,bg=col,fg="white",width=12,command=lambda n=name:choose(n)).grid(row=i//2,column=i%2,padx=5,pady=5,ipady=8)
        def tick():
            if not state["active"]:return
            state["time"]-=1;info.config(text=f"Score: {state['score']}  •  Time: {state['time']}")
            if state["time"]<=0:state["active"]=False;self.save_game("color_match",state["score"]);messagebox.showinfo("Finished",f"Correct: {state['score']}",parent=w)
            else:self.schedule(1000,tick)
        def start():state.update(active=True,time=45,score=0);nextq();tick()
        ttk.Button(w,text="Start",style="Accent.TButton",command=start).pack(pady=12)

                                          
    def start_pattern(self):
        w=self.dialog("Pattern Memory",460,520);self.game_header(w,"Pattern Memory","Watch the sequence, then repeat it.")
        state={"seq":[],"pos":0,"active":False,"showing":False,"score":0};status=ttk.Label(w,text="Press Start",font=("Segoe UI",13,"bold"));status.pack(pady=10);grid=ttk.Frame(w);grid.pack(pady=18)
        colors=["#e85d75","#4b8fe8","#43b78d","#e4b642"];buttons=[]
        def flash(i,on):buttons[i].config(bg=colors[i] if on else "#58657a")
        def playback(i=0):
            if i>=len(state["seq"]):state["showing"]=False;state["pos"]=0;status.config(text="Your turn — repeat the pattern");return
            idx=state["seq"][i];flash(idx,True);self.schedule(380,lambda:(flash(idx,False),self.schedule(180,lambda:playback(i+1))))
        def add():state["seq"].append(random.randrange(4));state["showing"]=True;status.config(text="Watch carefully...");playback()
        def press(i):
            if not state["active"] or state["showing"]:return
            flash(i,True);self.schedule(120,lambda:flash(i,False))
            if state["seq"][state["pos"]]!=i:state["active"]=False;self.save_game("pattern",state["score"]);status.config(text=f"Game over — level {state['score']}");return
            state["pos"]+=1
            if state["pos"]==len(state["seq"]):state["score"]+=1;status.config(text=f"Correct! Level {state['score']}");self.schedule(650,add)
        for i in range(4):b=tk.Button(grid,bg="#58657a",activebackground=colors[i],width=12,height=5,command=lambda n=i:press(n));b.grid(row=i//2,column=i%2,padx=6,pady=6);buttons.append(b)
        def start():state.update(seq=[],pos=0,active=True,showing=False,score=0);add()
        ttk.Button(w,text="Start / Restart",style="Accent.TButton",command=start).pack(pady=10)

                                          
    def start_reaction(self):
        w=self.dialog("Reaction Test",470,440);self.game_header(w,"Reaction Test","Wait for green, then click as quickly as possible.")
        area=tk.Button(w,text="Press Start",font=("Segoe UI",18,"bold"),bg="#58657a",fg="white",height=5,command=lambda:click());area.pack(fill="x",padx=30,pady=25)
        status=ttk.Label(w,text="False starts reset the round.");status.pack(pady=8);state={"phase":"idle","start":0,"job":None,"times":[]}
        def click():
            if state["phase"]=="wait":
                if state["job"]:
                    try:w.after_cancel(state["job"])
                    except tk.TclError:pass
                state["phase"]="idle";area.config(text="Too soon!",bg="#58657a");status.config(text="Wait for green next time.");return
            if state["phase"]=="go":
                ms=(time.perf_counter()-state["start"])*1000;state["times"].append(ms);state["phase"]="idle";area.config(text=f"{ms:.0f} ms\nClick to try again",bg="#58657a");status.config(text=f"Best: {min(state['times']):.0f} ms  •  Attempts: {len(state['times'])}");self.save_game("reaction",int(ms));return
            if state["phase"]=="idle":state["phase"]="wait";area.config(text="Wait...",bg="#b7791f");status.config(text="Don't click yet!");state["job"]=w.after(random.randint(1300,4200),go)
        def go():
            if state["phase"]!="wait":return
            state["phase"]="go";state["start"]=time.perf_counter();area.config(text="CLICK NOW!",bg="#199b67");status.config(text="Go!")
        ttk.Button(w,text="Reset attempts",command=lambda:(state.update(phase="idle",times=[]),area.config(text="Press Start",bg="#58657a"),status.config(text="Attempts cleared."))).pack(pady=10)

                                   
    def start_hangman(self):
        w=self.dialog("Hangman",520,560);self.game_header(w,"Hangman","Guess the word one letter at a time. Six misses allowed.")
        words=["planet","rainbow","keyboard","journey","puzzle","diamond","library","python","sunshine","mountain"]
        state={"word":random.choice(words),"guessed":set(),"miss":0,"done":False};drawing=ttk.Label(w,text="",font=("Consolas",15));drawing.pack(pady=8);display=ttk.Label(w,text="",font=("Segoe UI",25,"bold"));display.pack(pady=10);status=ttk.Label(w,text="6 tries remaining");status.pack(pady=5);keys=ttk.Frame(w);keys.pack(pady=10)
        def render():
            display.config(text=" ".join(ch.upper() if ch in state["guessed"] else "_" for ch in state["word"]));drawing.config(text="Misses: "+"●"*state["miss"]+"○"*(6-state["miss"]));status.config(text=f"{6-state['miss']} tries remaining")
        def guess(ch):
            if state["done"] or ch in state["guessed"]:return
            state["guessed"].add(ch)
            for b in keys.winfo_children():
                if b.cget("text")==ch.upper():b.config(state="disabled")
            if ch not in state["word"]:state["miss"]+=1
            render()
            if all(ch in state["guessed"] for ch in state["word"]):finish(True)
            elif state["miss"]>=6:finish(False)
        def finish(won):
            state["done"]=True;self.save_game("hangman",1 if won else 0);messagebox.showinfo("Round complete",("You got it! " if won else "The word was ")+state["word"],parent=w)
        for i,ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
            b=ttk.Button(keys,text=ch.upper(),width=4,command=lambda c=ch:guess(c));b.grid(row=i//7,column=i%7,padx=2,pady=3)
        ttk.Button(w,text="New word",command=lambda:(w.destroy(),self.start_hangman())).pack(pady=10);render()

                                          
    def start_puzzle(self):
        w=self.dialog("Sliding Puzzle",480,570);self.game_header(w,"Sliding Puzzle","Move tiles into order. The blank space is the final cell.")
        state={"tiles":list(range(1,16))+[0],"moves":0,"done":False};label=ttk.Label(w,text="Moves: 0");label.pack(pady=6);grid=ttk.Frame(w);grid.pack(pady=12);buttons=[]
        def render():
            for i,v in enumerate(state["tiles"]):buttons[i].config(text=str(v) if v else "",state="normal" if v else "disabled")
            label.config(text=f"Moves: {state['moves']}")
        def solved():return state["tiles"]==list(range(1,16))+[0]
        def move(i):
            if state["done"]:return
            empty=state["tiles"].index(0)
            if abs(i//4-empty//4)+abs(i%4-empty%4)!=1:return
            state["tiles"][i],state["tiles"][empty]=state["tiles"][empty],state["tiles"][i];state["moves"]+=1;render()
            if solved():state["done"]=True;self.save_game("puzzle",max(0,1000-state["moves"]));messagebox.showinfo("Solved",f"Puzzle completed in {state['moves']} moves!",parent=w)
        def shuffle():
            state.update(tiles=list(range(1,16))+[0],moves=0,done=False)
            for _ in range(180):
                empty=state["tiles"].index(0);opts=[i for i in range(16) if abs(i//4-empty//4)+abs(i%4-empty%4)==1];i=random.choice(opts);state["tiles"][empty],state["tiles"][i]=state["tiles"][i],state["tiles"][empty]
            render()
        for i in range(16):b=ttk.Button(grid,text="",width=6,command=lambda n=i:move(n));b.grid(row=i//4,column=i%4,padx=4,pady=4,ipady=12);buttons.append(b)
        ttk.Button(w,text="Shuffle",command=shuffle).pack(pady=10);shuffle()

    def close(self):
        self.cancel_callbacks()
        try:self.db.close()
        finally:self.root.destroy()

    def run(self):self.root.mainloop()


if __name__ == "__main__":
    GameCenter().run()

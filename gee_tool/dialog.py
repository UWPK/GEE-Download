"""Run Tk dialogs on the main thread of a dedicated Python process (macOS)."""
import json
import sys


def main():
    import tkinter as tk
    from tkinter import filedialog
    title = sys.argv[2] if len(sys.argv) > 2 else None
    root = tk.Tk()
    root.withdraw()
    try:
        if sys.argv[1] == 'file':
            path = filedialog.askopenfilename(parent=root, title=title or '选择文件')
        else:
            path = filedialog.askdirectory(parent=root, title=title or '选择下载根目录')
        print(json.dumps({'path': path}))
    finally:
        root.destroy()


if __name__ == '__main__':
    main()

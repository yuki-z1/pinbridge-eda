"""支持 `python -m pinbridge_eda` 直接调用统一 CLI。"""

from pinbridge_eda.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

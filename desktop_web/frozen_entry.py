"""以包方式调用 Web 入口，保留现有相对导入和资源定位。"""

from desktop_web.__main__ import main


if __name__ == "__main__":
    raise SystemExit(main())

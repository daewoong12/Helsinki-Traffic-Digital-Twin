"""기존 교통 검사 명령으로도 PC의 공통 원본 검사를 실행한다."""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import RING1
from Validation.check_raw import main


if __name__ == "__main__":
    raise SystemExit(main(RING1))

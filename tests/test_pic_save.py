"""픽업존 저장 → 기준점 4개 반영 → 재계산 확인 (DB·로봇 없이 실행)
Run: python3 -m unittest tests.test_pic_save -v
"""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# BREWX(bx001) 픽업존 기준점 4개 + 시퀀스에 필요한 관절 포인트
COLS = ["name", "j1", "j2", "j3", "j4", "j5", "j6", "x", "y", "z", "rx", "ry", "rz"]
J = [0, -55, -95, -210, -90, 0]
TABLE = {
    "PIC1_1_Up_L": [None] * 6 + [368, -525, 173, 90, 0, 0],
    "PIC1_2_Up_L": [None] * 6 + [368, -645, 173, 90, 0, 10],
    "PIC6_1_Up_L": [None] * 6 + [-366, -525, 173, 90, 0, 0],
    "PIC6_2_Up_L": [None] * 6 + [-366, -645, 173, 90, 0, -10],
    "PIC_App_J": J + [None] * 6,
    "HOME_J": J + [None] * 6,
}


class FakeCursor:
    rowcount = 1

    def execute(self, sql, params=None):
        if sql.strip().startswith("SELECT"):
            self.description = [(c,) for c in COLS]
            self.rows = [(n, *v) for n, v in TABLE.items()]
        else:  # UPDATE ... SET x,y,z,rx,ry,rz WHERE name
            *pose, name = params
            TABLE[name][6:] = list(pose)

    def fetchall(self):
        return self.rows


class FakeConn:
    def cursor(self):
        return FakeCursor()

    def commit(self):
        pass

    def close(self):
        pass


sys.modules["pymysql"] = types.SimpleNamespace(connect=lambda **kw: FakeConn())
sys.modules["ros.cup_service_client"] = types.SimpleNamespace(CupServiceClient=Mock(side_effect=RuntimeError))

from data.points_manager import RobotPointsManager  # noqa: E402
from usecase.brewx_service import BrewXService  # noqa: E402


def xs(pm, r="1"):
    return [pm.points_dict[f"PIC{i}_{r}_Place_L"][0] for i in range(1, 7)]


class PicSaveTests(unittest.TestCase):
    def jog_and_save(self, svc, ui, place_name, deltas):
        svc.run(ui, controller=Mock())
        for axis, step in deltas:
            svc.jog_tcp(place_name, axis, step, controller=Mock())
        svc.save_point(place_name, controller=Mock())

    def test_pic12_and_pic61(self):
        pm = RobotPointsManager()
        svc = BrewXService(points_manager=pm)
        before = xs(pm)

        # pic12: X +5, Y +3
        self.jog_and_save(svc, "pic12", "PIC1_2_Place_L", [("x+", 5), ("y+", 3)])
        base = {n: TABLE[n][6:] for n in ("PIC1_1_Up_L", "PIC1_2_Up_L", "PIC6_1_Up_L", "PIC6_2_Up_L")}
        self.assertEqual(base["PIC1_1_Up_L"], [373, -525, 173, 90, 0, 0])
        self.assertEqual(base["PIC1_2_Up_L"], [373, -642, 173, 90, 0, 10])   # rz 유지
        self.assertEqual(base["PIC6_1_Up_L"], [-366, -525, 173, 90, 0, 0])
        self.assertEqual(base["PIC6_2_Up_L"], [-366, -642, 173, 90, 0, -10])
        diff = [round(a - b, 1) for a, b in zip(xs(pm), before)]
        self.assertEqual(diff, [5, 4, 3, 2, 1, 0])                           # 중간 칸 비례 이동
        self.assertTrue(all(pm.points_dict[f"PIC{i}_2_Place_L"][1] == -642 for i in range(1, 7)))

        # 재시작과 같은 결과인지
        saved = dict(pm.points_dict)
        restarted = RobotPointsManager()
        for i in range(1, 7):
            for r in ("1", "2"):
                for kind in ("Up_L", "Place_L"):
                    n = f"PIC{i}_{r}_{kind}"
                    self.assertEqual(saved[n], restarted.points_dict[n], n)

        # pic61: Y -2, Z -1 → 1열 Y와 전체 높이는 마지막 저장 기준
        self.jog_and_save(svc, "pic61", "PIC6_1_Place_L", [("y-", 2), ("z-", 1)])
        for n in ("PIC1_1_Up_L", "PIC1_2_Up_L", "PIC6_1_Up_L", "PIC6_2_Up_L"):
            self.assertEqual(TABLE[n][8], 172, n)
        self.assertEqual(TABLE["PIC1_1_Up_L"][7], -527)
        self.assertEqual(TABLE["PIC1_2_Up_L"][6], 373)                       # pic12에서 바꾼 1번 X 유지


if __name__ == "__main__":
    unittest.main()

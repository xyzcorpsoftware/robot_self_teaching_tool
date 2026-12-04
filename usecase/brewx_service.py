from os import name
import subprocess
import re

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
    
from ros.cup_service_client import CupServiceClient


class BrewXResult:
    def __init__(self, open_jog=True, jog_target=None, jog_mode="tcp", ui_extras=None):
        self.open_jog = open_jog
        self.jog_target = jog_target
        self.jog_mode = jog_mode
        self.ui_extras = ui_extras or {}


class BrewXService:
    def __init__(self, points_manager=None, slim=False):
        self.points_manager = points_manager
        self.slim = slim  # BrewX Slim: COF/POW 복귀가 Place -> App_J (Ret 미사용)

        self._tcp_cache = {}  # saved_point_name -> [x,y,z,rx,ry,rz]

        try:
            self.cup_client = CupServiceClient()
        except Exception as e:
            print(f"[SEQ][WARN] CupServiceClient init failed: {e}")
            self.cup_client = None

        # ✅ 저장 포인트명 기준으로 복귀 포인트를 만드는 규칙(필요시 계속 추가)
        # key: (starts_with, ends_with) 패턴
        # value: (down_suffix, ret_suffix, appj_name or suffix)
        self.RETURN_RULES = [
            # CUPn_Hold_L -> CUPn_Down_L -> CUPn_Ret_L -> CUPn_App_J
            ("CUP", "_Hold_L", ("_Down_L", "_Ret_L", "_App_J")),
            # ("ICE", "_Hold_L", ("_Hold_L", "_PreHold_L", "_App_J")),  # ICE는 별도 처리 -> App에서 분기가 발생함
            ("COF", "_Place_L", ("_Place_L", "_Up_L", "_Ret_L", "_App_J")),  # 그리퍼 동작 필요
            ("POW", "_Place_L", ("_Place_L", "_Up_L", "_Ret_L", "_App_J")),  # 그리퍼 동작 필요
        ]

        self.DEFAULT_RETURN_VEL = 25
        self.DEFAULT_RETURN_ACC = 25

    def cup_extract_async(self, ui_point_name: str):
        n = (ui_point_name or "").lower().strip()

        if not n.startswith("cup"):
            return

        num = n.replace("cup", "")
        if num not in ("1", "2", "3"):
            return

        ch = int(num)

        # ✅ UI 멈춤 없이 서비스 호출
        self.cup_client.dispense_async(
            channel=ch,
            on_done=lambda resp: print(f"[SEQ][CUP] ok: {resp}"),
            on_error=lambda e: print(f"[SEQ][CUP][ERR] {e}")
        )

    # ───────────── util ─────────────
    def _get_point(self, name: str):
        if self.points_manager is None:
            return None
        return self.points_manager.points_dict.get(name)

    def _set_point_cache(self, name: str, pose6):
        """✅ points_manager 캐시 반영 (DB 저장의 기준이 되는 값)"""
        if self.points_manager is None:
            return
        self.points_manager.points_dict[name] = list(pose6[:6])

    def _run_place_sequence(self, prefix: str, ui_name: str, controller, vel=30, acc=30):
        """
        공통 Place 시퀀스:
        {prefix}_App_J -> {prefix}_Up_L -> {prefix}_Place_L 이동 후
        jog용 캐시/points_dict 세팅
        """
        appj  = self._get_point(f"{prefix}_App_J")
        up    = self._get_point(f"{prefix}_Up_L")
        place = self._get_point(f"{prefix}_Place_L")

        missing = [k for k, v in {
            f"{prefix}_App_J": appj,
            f"{prefix}_Up_L": up,
            f"{prefix}_Place_L": place,
        }.items() if v is None]

        if missing:
            print(f"[SEQ][{prefix}][WARN] missing points: {missing}")
            return {"open_jog": True, "jog_target": ui_name}

        self._move_joint(controller, appj, vel=vel, acc=acc, point_name=f"{prefix}_App_J")
        self._move_linear(controller, up, vel=vel, acc=acc, point_name=f"{prefix}_Up_L")
        self._move_linear(controller, place, vel=vel, acc=acc, point_name=f"{prefix}_Place_L")
        

        # ✅ 저장 타겟(Place) 캐시 세팅
        saved_point = f"{prefix}_Place_L"  # coffee/powder는 항상 여기 저장
        self._tcp_cache[saved_point] = list(place[:6])
        self._set_point_cache(saved_point, place[:6])

        return {"open_jog": True, "jog_target": saved_point}

    def _resolve_saved_point_name(self, ui_point_name: str) -> str:
        """
        UI 이름(cup1) -> 실제 저장 포인트(CUP1_Hold_L)
        """
        n = (ui_point_name or "").lower().strip()

        # 이미 포인트 형식이면 그대로(대소문자만 정리)
        cup_num, is_fast = self._parse_cup_target(ui_point_name)
        if cup_num:
            if is_fast:
                return f"CUP{cup_num}_FAST_HOLD_L"
            return f"CUP{cup_num}_Hold_L"

        if "_" in ui_point_name:
            return ui_point_name.strip()

        if n.startswith("cup"):
            num = n.replace("cup", "")
            return f"CUP{num}_Hold_L"

        if n.startswith("ice"):
            num = n.replace("ice", "")
            return f"ICE{num}_Hold_L"

        if n.startswith("coffee"):
            return "COF_Place_L"

        if n.startswith("pow"):
            return "POW_Place_L"

        if n.startswith("pic") and len(n) == 5:
            par2 = n[3]
            par3 = n[4]
            return f"PIC{par2}_{par3}_Place_L"

        return ui_point_name.strip()

    def _parse_cup_target(self, label: str):
        compact = re.sub(r"[\s\-]+", "_", (label or "").lower().strip())
        is_fast = "fast" in compact

        match = re.search(r"cup[_]?(\d+)", compact)
        if not match and is_fast:
            match = re.search(r"fast(?:_mode)?[_]?(\d+)", compact)
        if not match:
            return None, False

        num = match.group(1)
        if num not in ("1", "2", "3"):
            return None, False
        return num, is_fast

    def _normalize_cup_label(self, num: str, is_fast: bool) -> str:
        return f"cup{num}_fast" if is_fast else f"cup{num}"

    def _parse_pic(self, ui_name: str):
        """
        UI 입력 'pic12' 형태에서 (par2, par3)를 파싱한다.
        par2: 1~6, par3: 1~2 아니면 (None, None) 반환.
        """
        n = (ui_name or "").lower().strip()
        try:
            if len(n) != 5 or not n.startswith("pic"):
                return None, None
            par2 = n[3]
            par3 = n[4]
            if par2 not in ("1", "2", "3", "4", "5", "6"):
                return None, None
            if par3 not in ("1", "2"):
                return None, None
            return par2, par3
        except Exception as e:
            print(f"[SEQ][WARN] _parse_pic failed: {e}")
            return None, None
    
    def _infer_point_name(self, position):
        if self.points_manager is None or position is None:
            return None
        try:
            pos = [float(v) for v in list(position)[:6]]
            for name, point in self.points_manager.points_dict.items():
                if point is None or len(point) != 6:
                    continue
                point_pos = [float(v) for v in list(point)[:6]]
                if all(abs(point_pos[i] - pos[i]) <= 1e-6 for i in range(6)):
                    return name
        except Exception:
            return None
        return None

    def _print_move_start(self, move_type: str, point_name: str, position, vel, acc, blendR=None):
        label = point_name or self._infer_point_name(position) or "UNKNOWN_POINT"
        line = "=" * 78
        print(f"\n========== [MOVE START] {label} ==========")
        if move_type == "MoveJ":
            print(f"[FR][MoveJ][{label}] joint={position} | vel={vel} | acc={acc}")
        else:
            print(f"[FR][MoveL][{label}] tcp={position} | vel={vel} | acc={acc} | blendR={blendR}")
        print(line)

    def _move_joint(self, controller, joints, vel=20, acc=20, point_name=None):
        if controller is None or joints is None:
            return
        if hasattr(controller, "move_joint"):
            self._print_move_start("MoveJ", point_name, joints, vel, acc)
            controller.move_joint(joints, vel=vel, acc=acc)

    def _move_linear(self, controller, pose, vel=20, acc=20, blendR=None, point_name=None):
        if controller is None or pose is None:
            return
        if hasattr(controller, "move_linear"):
            self._print_move_start("MoveL", point_name, pose, vel, acc, blendR)
            controller.move_linear(pose, vel=vel, acc=acc, blendR=blendR)

    def _move_gripper(self, controller, pos: int):
        if controller is None:
            return
        if hasattr(controller, "move_gripper"):
            controller.move_gripper(pos)

    # ───────────── public ─────────────
    def _print_saved_box(self, name: str, pose):
        line = "=" * 50
        print(f"\n{line}")
        print(f"   저장 완료 : {name}")
        print(f"   좌표 : {pose}")
        print(f"{line}\n")

    def save_point(self, ui_point_name: str, controller=None):
        if controller is None:
            return

        saved_point_name = self._resolve_saved_point_name(ui_point_name)

        # 🔥 캐시 우선
        pose6 = self.points_manager.points_dict.get(saved_point_name)

        if pose6 is None:
            print(f"[SEQ] save_point failed: no cached pose for {saved_point_name}")
            return

        pose6 = list(pose6[:6])
        
        # ✅ 2) PIC는 Place를 조그하지만 DB에는 Up를 저장해야 함
        if saved_point_name.startswith("PIC") and saved_point_name.endswith("_Place_L"):
            up_name = saved_point_name.replace("_Place_L", "_Up_L")
            up_pose = list(pose6)
            up_pose[2] += 30  # ✅ Place -> Up (Z + 30)

            print(f"[SEQ][PIC] save Up_L: {up_name} <- Place({saved_point_name}) + z30 -> {up_pose}")

            # 픽업존은 기준점 4개(PIC1_1/1_2/6_1/6_2_Up_L)의 X·Y·Z로만 계산된다.
            # pic12(1번·2열)는 1번 X·2열 Y·Z, pic61(6번·1열)은 6번 X·1열 Y·Z를 정하므로
            # 조정값을 기준점 4개에 일관되게 저장해야 재계산 후에도 유지된다. (rx,ry,rz는 각 점 값 유지)
            base_names = ("PIC1_1_Up_L", "PIC1_2_Up_L", "PIC6_1_Up_L", "PIC6_2_Up_L")
            base = {n: self._get_point(n) for n in base_names}
            corner_mode = getattr(self.points_manager, "pic_corner_mode", False)
            if corner_mode and up_name in base_names:
                # 네 모서리 방식(BREWX): 티칭한 모서리 하나만 저장 → 그 칸 Place·가운데 칸 재계산
                self.points_manager.update_point_in_db(up_name, up_pose)
                self.points_manager.reload_points()
                up = self._get_point(up_name)
                pl = self._get_point(saved_point_name)
                print(f"[SEQ][PIC] corner {up_name} Up={up[:3] if up else None} Place={pl[:3] if pl else None}")
            elif up_name in ("PIC1_2_Up_L", "PIC6_1_Up_L") and all(base.values()):
                a1, b1, c = base["PIC1_1_Up_L"][:3]
                a2, b2 = base["PIC6_1_Up_L"][0], base["PIC1_2_Up_L"][1]
                if up_name == "PIC1_2_Up_L":
                    a1, b2, c = up_pose[:3]
                else:
                    a2, b1, c = up_pose[:3]
                xyz = {"PIC1_1_Up_L": [a1, b1, c], "PIC1_2_Up_L": [a1, b2, c],
                       "PIC6_1_Up_L": [a2, b1, c], "PIC6_2_Up_L": [a2, b2, c]}
                for n in base_names:
                    self.points_manager.update_point_in_db(n, xyz[n] + list(base[n][3:6]))
                up_pose = xyz[up_name] + list(base[up_name][3:6])

                # 재시작과 같은 방식으로 다시 계산 → 저장 직후와 재시작 후 좌표가 같아진다
                self.points_manager.reload_points()
                for i in range(1, 7):
                    for r in ("1", "2"):
                        up = self._get_point(f"PIC{i}_{r}_Up_L")
                        pl = self._get_point(f"PIC{i}_{r}_Place_L")
                        # 생성 좌표는 소수 1자리 반올림이라 0.05 이내는 일치로 본다
                        ok = bool(up and pl) and abs(up[0] - pl[0]) < 0.06 and abs(up[1] - pl[1]) < 0.06 \
                            and abs(up[2] - pl[2] - 30) < 0.06
                        print(f"[SEQ][PIC] PIC{i}_{r} Up={up[:3] if up else None} Place={pl[:3] if pl else None} {'OK' if ok else 'MISMATCH'}")
            else:
                # 기준점이 없거나 다른 칸: 기존 방식(해당 Up만 저장)
                self.points_manager.update_point_in_db(up_name, up_pose)

            # 캐시도 Up 반영(다음 동작/복귀에 활용)
            self._set_point_cache(up_name, up_pose)

            # ✅ 저장 후 복귀는 Up 기준으로 호출(내부에서 Place도 같이 사용 가능)
            self._return_motion_after_save(up_name, controller,
                                        vel=self.DEFAULT_RETURN_VEL,
                                        acc=self.DEFAULT_RETURN_ACC)
            self._print_saved_box(up_name, up_pose)
            return

        # ✅ COF/POW: Place 조그 → Up 저장 (Z + 50)
        if (saved_point_name in ("COF_Place_L", "POW_Place_L")):
            up_name = saved_point_name.replace("_Place_L", "_Up_L")
            up_pose = list(pose6)
            up_pose[2] += 50  # ✅ Place -> Up

            print(f"[SEQ][{up_name.split('_')[0]}] save Up_L: {up_name} <- {saved_point_name} + z50 -> {up_pose}")
            self.points_manager.update_point_in_db(up_name, up_pose)
            self._set_point_cache(up_name, up_pose)
            self._return_motion_after_save(up_name, controller, vel=self.DEFAULT_RETURN_VEL, acc=self.DEFAULT_RETURN_ACC)
            self._print_saved_box(up_name, up_pose)
            return

        print(f"[SEQ] save_point: {saved_point_name} -> {pose6}")

        # DB 저장
        self.points_manager.update_point_in_db(saved_point_name, pose6)

        self._return_motion_after_save(
            saved_point_name,
            controller,
            vel=self.DEFAULT_RETURN_VEL,
            acc=self.DEFAULT_RETURN_ACC
        )
        # 저장 후 복귀
        self._print_saved_box(saved_point_name, pose6)
    
    # ───────────── return motion ─────────────
    def _return_motion_after_save(self, saved_point_name: str, controller, vel=45, acc=45):

        if controller is None:
            return

        name = (saved_point_name or "").strip()

        fast_cup_match = re.match(r"^CUP([1-3])_FAST_HOLD_L$", name)
        if fast_cup_match:
            num = fast_cup_match.group(1)
            step_names = [
                f"CUP{num}_FAST_HOLD_L",
                f"CUP{num}_FAST_APP_L",
                f"CUP{num}_App_J",
            ]
            self._do_return(step_names, controller, vel, acc)
            return

        # ✅ PIC: saved는 Up_L로 들어온다
        if name.startswith("PIC") and name.endswith("_Up_L"):
            # 예: PIC6_1_Up_L
            try:
                head = name.split("_")[0]           # "PIC6"
                par3 = name.split("_")[1]           # "1" or "2"
                par2 = head.replace("PIC", "")      # "6"
            except Exception:
                print(f"[SEQ][RETURN][PIC][WARN] cannot parse: {name}")
                return

            up_name = name
            place_name = name.replace("_Up_L", "_Place_L")
            ret_name = f"PIC{par2}_{par3}_Ret_L"
            ret_up_name = f"PIC{par2}_Ret_Up_L"
            pic_app_j = "PIC_App_J"
            home_j = "HOME_J"

            # ✅ Place는 캐시에 남아있을 가능성이 큼(조그 누적값)
            place = self._get_point(place_name)
            if place is None:
                # fallback: Up에서 z-30으로 Place 추정
                up = self._get_point(up_name)
                if up:
                    place = list(up[:6])
                    place[2] -= 30.0

            ret = self._get_point(ret_name)
            ret_up = self._get_point(ret_up_name)
            appj = self._get_point(pic_app_j)
            home = self._get_point(home_j)

            print(f"[SEQ][RETURN][PIC] {place_name} -> {ret_name} -> {ret_up_name} -> ({pic_app_j if par2=='6' else 'skip'}) -> {home_j}")

            if place:  self._move_linear(controller, place, vel=vel, acc=acc)
            if ret:    self._move_linear(controller, ret,   vel=60, acc=60)
            if ret_up: self._move_linear(controller, ret_up,vel=60, acc=60)
            if par2 == "6" and appj:
                self._move_joint(controller, appj, vel=60, acc=60)
            if home:
                self._move_joint(controller, home, vel=60, acc=60)
            return

        # ✅ ICE: ICE{n}_Hold_L -> ICE{n}_PreHold_L -> ICE_App_J
        if name.startswith("ICE") and name.endswith("_Hold_L"):
            num = name.replace("ICE", "").replace("_Hold_L", "")
            hold = self._get_point(f"ICE{num}_Hold_L")
            pre  = self._get_point(f"ICE{num}_PreHold_L")
            appj = self._get_point("ICE_App_J")

            missing = [n for n, p in [
                (f"ICE{num}_Hold_L", hold),
                (f"ICE{num}_PreHold_L", pre),
                ("ICE_App_J", appj),
            ] if p is None]

            if missing:
                print(f"[SEQ][RETURN][ICE][WARN] missing points: {missing}")
                return

            print(f"[SEQ][RETURN][ICE] {name} -> ICE{num}_PreHold_L -> ICE_App_J (vel={vel} acc={acc})")
            self._move_linear(controller, hold, vel=vel, acc=acc)
            self._move_linear(controller, pre,  vel=vel, acc=acc)
            self._move_joint(controller,  appj, vel=vel, acc=acc)
            return

        # ✅ CUP: CUPn_Hold_L -> CUPn_Down_L -> CUPn_Ret_L -> CUPn_App_J
        if name.startswith("CUP") and name.endswith("_Hold_L"):
            base = name[:-len("_Hold_L")]
            step_names = [
                f"{base}_Hold_L",
                f"{base}_Down_L",
                f"{base}_Ret_L",
                f"{base}_App_J",
            ]
            self._do_return(step_names, controller, vel, acc)
            return

        # ✅ Slim COF/POW: Place_L -> App_J (slim.py place_motion 기준)
        if self.slim and (name.startswith("COF") or name.startswith("POW")):
            prefix = name.split("_")[0]
            self._do_return([f"{prefix}_Place_L", f"{prefix}_App_J"], controller, vel, acc)
            return

        # ✅ COF: COF_Place_L -> COF_Up_L -> COF_Ret_L -> COF_App_L
        if name.startswith("COF"):
            step_names = ["COF_Place_L", "COF_Up_L", "COF_Ret_L", "COF_App_L"]
            self._do_return(step_names, controller, vel, acc)
            return

        # ✅ POW: POW_Place_L -> POW_Up_L -> POW_Ret_L -> POW_App_L
        if name.startswith("POW"):
            step_names = ["POW_Place_L", "POW_Up_L", "POW_Ret_L", "POW_App_L"]
            self._do_return(step_names, controller, vel, acc)
            return

        print(f"[SEQ][RETURN] no rule for {name} (skip)")

    def _do_return(self, step_names, controller, vel, acc):
        points = [self._get_point(n) for n in step_names]
        missing = [n for n, p in zip(step_names, points) if p is None]
        if missing:
            print(f"[SEQ][RETURN][WARN] skipped, missing points: {missing}")
            return

        print(f"[SEQ][RETURN] vel={vel} acc={acc}: " + " -> ".join(step_names))
        for nm, pt in zip(step_names[:-1], points[:-1]):
            self._move_linear(controller, pt, vel=vel, acc=acc, point_name=nm)
        last_name, last_pt = step_names[-1], points[-1]
        if last_name.endswith("_J"):
            self._move_joint(controller, last_pt, vel=vel, acc=acc, point_name=last_name)
        else:
            self._move_linear(controller, last_pt, vel=vel, acc=acc, point_name=last_name)

    def run(self, ui_name: str, controller=None):
        """
        main_window에서 호출하는 entrypoint.
        cup 버튼이면: App_J -> Ret_L -> Down_L -> Hold_L 이동 후 jog 열기
        """
        if controller is None:
            return {"open_jog": True, "jog_target": ui_name}

        n = (ui_name or "").lower().strip()

        cup_num, is_fast_cup = self._parse_cup_target(ui_name)
        if cup_num and is_fast_cup:
            prefix = f"CUP{cup_num}"
            appj = self._get_point(f"{prefix}_App_J")
            fast_app = self._get_point(f"{prefix}_FAST_APP_L")
            fast_hold = self._get_point(f"{prefix}_FAST_HOLD_L")
            jog_label = self._normalize_cup_label(cup_num, True)

            missing = [k for k, v in {
                f"{prefix}_App_J": appj,
                f"{prefix}_FAST_APP_L": fast_app,
                f"{prefix}_FAST_HOLD_L": fast_hold,
            }.items() if not v]

            if missing:
                print(f"[SEQ][CUP_FAST][WARN] missing points: {missing}")
                return {"open_jog": True, "jog_target": jog_label}

            self._move_joint(controller, appj, vel=20, acc=20, point_name=f"{prefix}_App_J")
            self._move_gripper(controller, pos=100)
            self._move_linear(controller, fast_app, vel=20, acc=20, point_name=f"{prefix}_FAST_APP_L")
            self._move_linear(controller, fast_hold, vel=20, acc=20, point_name=f"{prefix}_FAST_HOLD_L")
            self._move_gripper(controller, pos=7)

            saved_point = f"{prefix}_FAST_HOLD_L"
            self._tcp_cache[saved_point] = list(fast_hold[:6])
            self._set_point_cache(saved_point, fast_hold[:6])

            return {"open_jog": True, "jog_target": jog_label}

        if n.startswith("cup"):
            num = n.replace("cup", "")
            if num not in ("1", "2", "3"):
                return {"open_jog": True, "jog_target": ui_name}

            prefix = f"CUP{num}"
            appj = self._get_point(f"{prefix}_App_J")
            ret  = self._get_point(f"{prefix}_Ret_L")
            down = self._get_point(f"{prefix}_Down_L")
            hold = self._get_point(f"{prefix}_Hold_L")

            missing = [k for k,v in {
                f"{prefix}_App_J": appj,
                f"{prefix}_Ret_L": ret,
                f"{prefix}_Down_L": down,
                f"{prefix}_Hold_L": hold,
            }.items() if not v]

            if missing:
                print(f"[SEQ][CUP][WARN] missing points: {missing}")
                return {"open_jog": True, "jog_target": ui_name}
            
            self._move_gripper(controller, pos=7)  # 그리퍼 닫기
            self._move_joint(controller, appj, vel=20, acc=20, point_name=f"{prefix}_App_J")
            self._move_linear(controller, ret, vel=20, acc=20, point_name=f"{prefix}_Ret_L")
            self._move_linear(controller, down, vel=20, acc=20, point_name=f"{prefix}_Down_L")
            self._move_linear(controller, hold, vel=20, acc=20, point_name=f"{prefix}_Hold_L")

            # 캐시 초기화(hold 기준)
            self._tcp_cache[f"{prefix}_Hold_L"] = list(hold[:6])

            return {"open_jog": True, "jog_target": ui_name}

        if n.startswith("ice"):
            num = n.replace("ice", "")
            if num not in ("1", "2"):
                return {"open_jog": True, "jog_target": ui_name}

            appj = self._get_point("ICE_App_J")
            prehold = self._get_point(f"ICE{num}_PreHold_L")
            hold = self._get_point(f"ICE{num}_Hold_L")

            missing = [k for k, v in {
                "ICE_App_J": appj,
                f"ICE{num}_PreHold_L": prehold,
                f"ICE{num}_Hold_L": hold,
            }.items() if v is None]

            if missing:
                print(f"[SEQ][ICE][WARN] missing points: {missing}")
                return {"open_jog": True, "jog_target": ui_name}

            # ✅ ICE 시퀀스: App_J -> PreHold_L -> Hold_L
            self._move_joint(controller, appj, vel=60, acc=60, point_name="ICE_App_J")
            self._move_linear(controller, prehold, vel=20, acc=20, point_name=f"ICE{num}_PreHold_L")
            self._move_linear(controller, hold, vel=20, acc=20, point_name=f"ICE{num}_Hold_L")

            # ✅ jog 기준값(hold)을 캐시 + points_dict에 세팅 (누적 조그 저장용)
            saved_point = self._resolve_saved_point_name(ui_name)  # ICE1_Hold_L / ICE2_Hold_L
            self._tcp_cache[saved_point] = list(hold[:6])
            self._set_point_cache(saved_point, hold[:6])

            return {"open_jog": True, "jog_target": ui_name}
        
        if n in ("cof", "coffee") or n.startswith("cof") or n.startswith("coffee"):
            # normalize to "coffee" label for legacy usage
            if n.startswith("cof"):
                num = n.replace("cof", "") or "1"
                ui_name = f"coffee{num}"
            return self._run_place_sequence("COF", ui_name, controller, vel=20, acc=20)

        if n in ("pow", "powder") or n.startswith("pow"):
            # normalize to "pow" label for legacy usage
            if n in ("pow", "powder"):
                ui_name = "pow1"
            return self._run_place_sequence("POW", ui_name, controller, vel=20, acc=20)

        if n.startswith("pic") and len(n) == 5:
            par2, par3 = self._parse_pic(ui_name)
            if par2 is None:
                return {"open_jog": True, "jog_target": ui_name}

            home = self._get_point("HOME_J")
            pic_app_j = self._get_point("PIC_App_J")
            app_l = self._get_point(f"PIC{par2}_App_L")
            up_l = self._get_point(f"PIC{par2}_{par3}_Up_L")
            place_l = self._get_point(f"PIC{par2}_{par3}_Place_L")

            missing = [k for k,v in {
                "HOME_J": home,
                "PIC_App_J": pic_app_j,
                f"PIC{par2}_App_L": app_l,
                f"PIC{par2}_{par3}_Up_L": up_l,
                f"PIC{par2}_{par3}_Place_L": place_l,
            }.items() if v is None]

            if missing:
                print(f"[SEQ][PIC][WARN] missing points: {missing}")
                return {"open_jog": True, "jog_target": ui_name}

            # 원본 속도
            self._move_joint(controller, home, vel=30, acc=15, point_name="HOME_J")
            self._move_joint(controller, pic_app_j, vel=60, acc=60, point_name="PIC_App_J")
            self._move_linear(controller, app_l, vel=60, acc=60, blendR=30.0, point_name=f"PIC{par2}_App_L")
            self._move_linear(controller, up_l, vel=60, acc=60, point_name=f"PIC{par2}_{par3}_Up_L")
            self._move_linear(controller, place_l, vel=20, acc=15, point_name=f"PIC{par2}_{par3}_Place_L")

            # ✅ 조그는 Place를 기준으로 누적
            place_name = f"PIC{par2}_{par3}_Place_L"
            self._tcp_cache[place_name] = list(place_l[:6])
            self._set_point_cache(place_name, place_l[:6])

            # ✅ JogDialog의 target_name을 place_name으로 열어야 jog_tcp가 Place를 움직임
            return {"open_jog": True, "jog_target": place_name}

        return {"open_jog": True, "jog_target": ui_name}

    def jog_tcp(self, ui_point_name: str, direction: str, step: float, controller=None):
        if controller is None:
            print("[SEQ] jog_tcp ignored: controller is None")
            return

        saved_point = self._resolve_saved_point_name(ui_point_name)

        # 1) 기준 pose: _tcp_cache -> points_dict
        pose = self._tcp_cache.get(saved_point)
        if pose is None:
            pose = self._get_point(saved_point)
            if pose is None:
                print(f"[SEQ] jog_tcp failed: base point not found: {saved_point}")
                return
            pose = list(pose[:6])
            self._tcp_cache[saved_point] = pose

        # 2) delta
        dx = dy = dz = 0.0
        if direction == "x+":
            dx = step
        elif direction == "x-":
            dx = -step
        elif direction == "y+":
            dy = step
        elif direction == "y-":
            dy = -step
        elif direction == "z+":
            dz = step
        elif direction == "z-":
            dz = -step
        else:
            print(f"[SEQ] jog_tcp unknown direction: {direction}")
            return

        # 3) 누적
        new_pose = list(pose)
        new_pose[0] += dx
        new_pose[1] += dy
        new_pose[2] += dz

        self._tcp_cache[saved_point] = new_pose

        # ✅ 중요: points_manager cache에도 반영 (Saved가 이 값을 저장함)
        self._set_point_cache(saved_point, new_pose)

        # 4) 이동
        self._move_linear(controller, new_pose, vel=20, acc=20, point_name=saved_point)


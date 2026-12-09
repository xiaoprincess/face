"""Tests for no-camera competition demo mode and 4-corner quad calibration."""

from __future__ import annotations

import shutil
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import parts
from app import create_app
from core_models import User
from extensions import db
from hardware import HardwareService, HardwareUnavailable, NO_CAMERA_SIMULATED_IMAGE
from parts_models import Cabinet, CabinetComponent, PartApplication, SystemSetting
from quad_pointing import (
    DEFAULT_QUAD_TAG_IDS,
    interpolate_quad_grid,
    parse_tag_id_grid,
    resolve_tag_angles,
)

DEVICE_HEADERS = {"X-Device-Token": "no-cam-token"}
CSRF_HEADERS = {"X-CSRF-Token": "no-cam-csrf"}


class FakeMotor:
    def __init__(self):
        self.speeds = []
        self.angles = []

    def setSpeed(self, value):
        self.speeds.append(value)

    def turnAngle(self, angle, direction):
        self.angles.append((angle, direction))


class QuadPointingTests(unittest.TestCase):
    def test_rectangle_3x3_grid_layout_1_to_9(self):
        corners = {
            "tl": (-20.0, -10.0),
            "tr": (20.0, -10.0),
            "bl": (-20.0, 10.0),
            "br": (20.0, 10.0),
        }
        grid = interpolate_quad_grid(corners)
        self.assertEqual([cell["tag_id"] for cell in grid], [1, 2, 3, 4, 5, 6, 7, 8, 9])
        expected = {
            1: (-20.0, -10.0),
            2: (0.0, -10.0),
            3: (20.0, -10.0),
            4: (-20.0, 0.0),
            5: (0.0, 0.0),
            6: (20.0, 0.0),
            7: (-20.0, 10.0),
            8: (0.0, 10.0),
            9: (20.0, 10.0),
        }
        for cell in grid:
            self.assertEqual((cell["pan"], cell["tilt"]), expected[cell["tag_id"]])

    def test_trapezoid_bilinear_interpolation_and_custom_tags(self):
        corners = {
            "tl": (-10.0, -20.0),
            "tr": (30.0, -10.0),
            "bl": (-30.0, 20.0),
            "br": (50.0, 30.0),
        }
        custom_tags = (11, 12, 13, 14, 15, 16, 17, 18, 19)
        grid = interpolate_quad_grid(corners, tag_ids=custom_tags)
        self.assertEqual([cell["tag_id"] for cell in grid], list(custom_tags))
        # Center (u=0.5, v=0.5) is exact average of all four corners.
        self.assertEqual(resolve_tag_angles(15, corners, tag_ids=custom_tags), (10.0, 5.0))
        # Top midpoint (u=0.5, v=0.0)
        self.assertEqual(resolve_tag_angles(12, corners, tag_ids=custom_tags), (10.0, -15.0))
        self.assertIsNone(resolve_tag_angles(1, corners, tag_ids=custom_tags))

    def test_invalid_quad_and_tag_grid_rejected(self):
        for bad in ("1,2,3", "1,1,2,3,4,5,6,7,8", "1,2,3,4,5,6,7,8,999", "a,b,c,d,e,f,g,h,i"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_tag_id_grid(bad)
        self.assertEqual(parse_tag_id_grid(""), DEFAULT_QUAD_TAG_IDS)

        with self.assertRaises(ValueError):
            interpolate_quad_grid(
                {"tl": (181.0, 0.0), "tr": (0, 0), "bl": (0, 0), "br": (0, 0)}
            )
        with self.assertRaises(ValueError):
            interpolate_quad_grid(
                {"tl": (float("nan"), 0.0), "tr": (0, 0), "bl": (0, 0), "br": (0, 0)}
            )


class HardwareNoCameraTests(unittest.TestCase):
    def setUp(self):
        self.service = HardwareService()
        self.x = FakeMotor()
        self.y = FakeMotor()
        self.led = Mock()
        self.service._pan_tilt = {
            "x_motor": self.x,
            "y_motor": self.y,
            "turn_led": self.led,
            "look_at": Mock(side_effect=AssertionError("lookAt must not run")),
        }

    def test_status_reports_available_in_no_camera_mode_without_picamera_or_baidu(self):
        with patch("importlib.util.find_spec", return_value=None):
            status = self.service.status({"PARTS_NO_CAMERA_MODE": True})
        self.assertTrue(status["available"])
        self.assertTrue(status["no_camera_mode"])
        self.assertTrue(status["camera"]["available"])
        self.assertTrue(status["face"]["available"])

    def test_capture_face_at_position_waits_and_turns_back_without_camera(self):
        stages = []
        started = time.monotonic()
        with patch.dict(sys.modules, {"picamera2": None}):
            image = self.service.capture_face_at_position(
                12.0,
                -6.0,
                on_stage=stages.append,
                simulate_camera=True,
                face_wait_seconds=0.12,
            )
        elapsed = time.monotonic() - started
        self.assertEqual(image, NO_CAMERA_SIMULATED_IMAGE)
        self.assertGreaterEqual(elapsed, 0.1)
        self.assertEqual(stages, ["face_position", "capture", "return_position"])
        # Only turnAngle is used for movement; setSpeed only receives 0 for stop safety.
        self.assertEqual(self.x.angles, [(9.0, 0), (3.0, 0), (9.0, 1), (3.0, 1)])
        self.assertEqual(self.y.angles, [(6.0, 1), (6.0, 0)])
        self.assertTrue(all(speed == 0 for speed in self.x.speeds + self.y.speeds))
        self.assertEqual(self.service.get_position(), {"pan": 0.0, "tilt": 0.0})

    def test_capture_face_until_matched_waits_and_never_touches_picamera(self):
        stages = []
        cancel = threading.Event()
        started = time.monotonic()
        with patch.dict(sys.modules, {"picamera2": None}):
            result = self.service.capture_face_until_matched(
                9.0,
                9.0,
                lambda payload: ((payload == NO_CAMERA_SIMULATED_IMAGE, 98.0), None),
                deadline=time.monotonic() + 5.0,
                cancel_event=cancel,
                on_stage=lambda name, msg=None: stages.append(name),
                simulate_camera=True,
                face_wait_seconds=0.12,
            )
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.1)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(stages, ["face_position", "face_verify", "return_position"])
        self.assertEqual(self.x.angles, [(9.0, 0), (9.0, 1)])
        self.assertEqual(self.y.angles, [(9.0, 0), (9.0, 1)])
        self.assertTrue(all(speed == 0 for speed in self.x.speeds + self.y.speeds))
        self.assertEqual(self.service.get_position(), {"pan": 0.0, "tilt": 0.0})

    def test_cancel_during_simulated_face_wait_stops_without_returning(self):
        cancel = threading.Event()
        timer = threading.Timer(0.06, cancel.set)
        timer.start()
        try:
            with self.assertRaisesRegex(HardwareUnavailable, "取消"):
                self.service.capture_face_at_position(
                    9.0,
                    9.0,
                    cancel_event=cancel,
                    simulate_camera=True,
                    face_wait_seconds=2.0,
                )
        finally:
            timer.cancel()
        # Moved once, did not run reverse turnAngle after cancel.
        self.assertEqual(self.x.angles, [(9.0, 0)])
        self.assertEqual(self.y.angles, [(9.0, 0)])
        self.assertEqual(self.led.call_args.args, (False,))

    def test_point_to_cabinet_status_with_target_angles_uses_turnAngle_only(self):
        stages = []
        with patch.dict(sys.modules, {"picamera2": None, "apriltag": None, "cv2": None}):
            result = self.service.point_to_cabinet_status(
                5,
                delay=0.05,
                timeout=5.0,
                on_stage=stages.append,
                target_angles=(12.0, -4.0),
            )
        self.assertEqual(result["status"], "aligned")
        self.assertTrue(result["stop_confirmed"])
        self.assertEqual(result["mode"], "quad_coordinates")
        self.assertEqual(stages, ["tag_search", "align", "hold", "return_position", "cleanup"])
        self.assertEqual(self.x.angles, [(9.0, 0), (3.0, 0), (9.0, 1), (3.0, 1)])
        self.assertEqual(self.y.angles, [(4.0, 1), (4.0, 0)])
        self.assertTrue(all(speed == 0 for speed in self.x.speeds + self.y.speeds))
        self.assertGreaterEqual(len(self.led.call_args_list), 2)
        self.assertEqual(self.led.call_args_list[0].args, (True,))
        self.assertTrue(all(c.args == (False,) for c in self.led.call_args_list[1:]))
        self.assertEqual(self.service.get_position(), {"pan": 0.0, "tilt": 0.0})

    def test_jog_home_and_zero_track_position(self):
        pos = self.service.jog_angles(10.0, -5.0, laser_on=True)
        self.assertEqual(pos, {"pan": 10.0, "tilt": -5.0})
        self.assertEqual([c.args for c in self.led.call_args_list], [(True,)])

        pos = self.service.return_home()
        self.assertEqual(pos, {"pan": 0.0, "tilt": 0.0})
        self.assertEqual(self.led.call_args_list[-1].args, (False,))

        self.service.jog_angles(6.0, 3.0, laser_on=False)
        self.assertEqual(self.service.reset_origin(), {"pan": 0.0, "tilt": 0.0})


class NoCameraWebIntegrationTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parent / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.temp_dir = base / ("nocam-" + str(time.time_ns()))
        self.temp_dir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, str(self.temp_dir), True)

        self.x = FakeMotor()
        self.y = FakeMotor()
        self.led = Mock()
        self.hw = HardwareService()
        self.hw._pan_tilt = {
            "x_motor": self.x,
            "y_motor": self.y,
            "turn_led": self.led,
            "look_at": Mock(side_effect=AssertionError("lookAt must not run")),
        }
        self.enterContext(patch("parts.hardware", self.hw))
        # Ensure agent_yuntai.panTilt appears installed to status() without real Pi libs.
        from importlib.machinery import ModuleSpec

        fake_agent = types.ModuleType("agent_yuntai")
        fake_agent.__spec__ = ModuleSpec("agent_yuntai", None, is_package=True)
        fake_pan_tilt = types.ModuleType("agent_yuntai.panTilt")
        fake_pan_tilt.__spec__ = ModuleSpec("agent_yuntai.panTilt", None)
        fake_agent.panTilt = fake_pan_tilt
        self.enterContext(
            patch.dict(
                sys.modules,
                {"agent_yuntai": fake_agent, "agent_yuntai.panTilt": fake_pan_tilt},
            )
        )

        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret",
                "SQLALCHEMY_DATABASE_URI": "sqlite://",
                "UPLOAD_FOLDER": str(self.temp_dir / "uploads"),
                "PARTS_DEVICE_TOKEN": "no-cam-token",
                "PARTS_SKIP_FACE_VERIFICATION": False,
                "PARTS_NO_CAMERA_MODE": True,
                "PARTS_TAG_TEST_ENABLED": True,
            }
        )
        with self.app.app_context():
            admin = User(id=1, username="admin", email="admin@example.test", password_hash="x", role="admin")
            member = User(id=2, username="alice", email="alice@example.test", password_hash="x", role="user")
            cabinet = Cabinet(
                id=1,
                cabinet_number="5",
                equipment_name="演示零件",
                components=[CabinetComponent(id=1, component_name="AO3401A", quantity=10, unit="个")],
            )
            db.session.add_all([admin, member, cabinet])
            SystemSetting.set_value("laser_delay", "0.02")
            SystemSetting.set_value("face_pan_angle", "10")
            SystemSetting.set_value("face_tilt_angle", "-5")
            SystemSetting.set_value("face_sim_wait_seconds", "0.05")
            SystemSetting.set_value("demo_face_user_id", "2")
            SystemSetting.set_value("quad_tl_pan", "-20")
            SystemSetting.set_value("quad_tl_tilt", "-10")
            SystemSetting.set_value("quad_tr_pan", "20")
            SystemSetting.set_value("quad_tr_tilt", "-10")
            SystemSetting.set_value("quad_bl_pan", "-20")
            SystemSetting.set_value("quad_bl_tilt", "10")
            SystemSetting.set_value("quad_br_pan", "20")
            SystemSetting.set_value("quad_br_tilt", "10")
            SystemSetting.set_value("quad_configured", "1")
            db.session.commit()

        self.admin_client = self.login_client(1)
        self.user_client = self.login_client(2)

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def login_client(self, user_id):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess["_user_id"] = str(user_id)
            sess["_fresh"] = True
            sess["_csrf_token"] = "no-cam-csrf"
        return client

    def test_quad_page_permissions_and_save(self):
        self.assertEqual(self.user_client.get("/parts/admin/quad").status_code, 403)
        self.assertEqual(
            self.user_client.post("/parts/api/admin/quad/home", headers=CSRF_HEADERS, json={}).status_code,
            403,
        )
        # Missing CSRF rejected
        self.assertEqual(
            self.admin_client.post("/parts/api/admin/quad/home", json={}).status_code,
            400,
        )

        page = self.admin_client.get("/parts/admin/quad")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("四点坐标标定", html)
        self.assertIn("Tag 5", html)

        resp = self.admin_client.post(
            "/parts/admin/quad",
            headers=CSRF_HEADERS,
            data={
                "quad_tl_pan": "-30",
                "quad_tl_tilt": "-15",
                "quad_tr_pan": "10",
                "quad_tr_tilt": "-15",
                "quad_bl_pan": "-30",
                "quad_bl_tilt": "15",
                "quad_br_pan": "10",
                "quad_br_tilt": "15",
                "face_sim_wait_seconds": "5",
                "demo_face_user_id": "2",
                "quad_tag_ids": "1,2,3,4,5,6,7,8,9",
            },
        )
        self.assertEqual(resp.status_code, 302)
        with self.app.app_context():
            self.assertEqual(float(SystemSetting.get_value("quad_tl_pan")), -30.0)
            self.assertEqual(float(SystemSetting.get_value("face_sim_wait_seconds")), 5.0)

    def test_admin_quad_api_endpoints_drive_gimbal(self):
        jog = self.admin_client.post(
            "/parts/api/admin/quad/jog",
            headers=CSRF_HEADERS,
            json={"delta_pan": 5, "delta_tilt": -5, "laser_on": True},
        )
        self.assertEqual(jog.status_code, 200)
        self.assertEqual(jog.json["position"], {"pan": 5.0, "tilt": -5.0})

        zero = self.admin_client.post("/parts/api/admin/quad/zero", headers=CSRF_HEADERS, json={})
        self.assertEqual(zero.status_code, 200)
        self.assertEqual(zero.json["position"], {"pan": 0.0, "tilt": 0.0})

        test_pt = self.admin_client.post(
            "/parts/api/admin/quad/test-point",
            headers=CSRF_HEADERS,
            json={"tag_id": 9, "delay": 0.01},
        )
        self.assertEqual(test_pt.status_code, 200)
        self.assertEqual(test_pt.json["result"]["pan"], 20.0)
        self.assertEqual(test_pt.json["result"]["tilt"], 10.0)
        self.assertEqual(test_pt.json["position"], {"pan": 0.0, "tilt": 0.0})

        test_face = self.admin_client.post(
            "/parts/api/admin/quad/test-face",
            headers=CSRF_HEADERS,
            json={"wait_seconds": 0.02},
        )
        self.assertEqual(test_face.status_code, 200)
        self.assertEqual(test_face.json["position"], {"pan": 0.0, "tilt": 0.0})

    def test_device_borrow_works_without_camera_and_triggers_quad_pointing(self):
        status_resp = self.admin_client.get("/parts/api/hardware/status")
        self.assertEqual(status_resp.status_code, 200)
        self.assertTrue(status_resp.json["available"])

        with patch.object(self.hw, "point_to_cabinet_status", wraps=self.hw.point_to_cabinet_status) as spy:
            borrow_resp = self.admin_client.post(
                "/parts/api/device/borrow",
                headers=DEVICE_HEADERS,
                json={"component_id": 1, "quantity": 2, "request_id": "nocam-borrow-1"},
            )
            self.assertEqual(borrow_resp.status_code, 201)
            self.assertEqual(borrow_resp.json["username"], "alice")
            # Wait briefly for background guidance thread to finish pointing to tag 5.
            deadline = time.monotonic() + 5.0
            guidance = None
            while time.monotonic() < deadline:
                detail = self.admin_client.get(
                    f"/parts/api/applications/{borrow_resp.json['record_id']}"
                ).json
                guidance = detail["guidance_status"]
                if guidance == "aligned":
                    break
                time.sleep(0.05)
            self.assertEqual(guidance, "aligned")
            spy.assert_called_once()
            self.assertEqual(spy.call_args.kwargs["target_angles"], (0.0, 0.0))

        # Face turn + return happened (10, -5) and (-10, 5)
        self.assertGreaterEqual(len(self.x.angles), 2)
        with self.app.app_context():
            self.assertEqual(db.session.get(CabinetComponent, 1).quantity, 8)

    def test_device_tag_test_works_without_camera_for_tag_1_to_9(self):
        # Tag 3 maps to TR = (20.0, -10.0)
        start = self.admin_client.post(
            "/parts/api/device/tag-test",
            headers=DEVICE_HEADERS,
            json={"tag_id": 3, "request_id": "nocam-tag-3", "timeout_seconds": 20},
        )
        self.assertEqual(start.status_code, 202)
        deadline = time.monotonic() + 5.0
        snapshot = None
        while time.monotonic() < deadline:
            resp = self.admin_client.get(
                "/parts/api/device/tag-test/nocam-tag-3", headers=DEVICE_HEADERS
            )
            snapshot = resp.json
            if snapshot.get("terminal"):
                break
            time.sleep(0.05)
        self.assertEqual(snapshot["state"], "done")
        self.assertEqual(snapshot["username"], "alice")
        self.assertEqual(snapshot["result"]["point"]["pan"], 20.0)
        self.assertEqual(snapshot["result"]["point"]["tilt"], -10.0)
        self.assertEqual(snapshot["result"]["point"]["mode"], "quad_coordinates")
        with self.app.app_context():
            self.assertEqual(PartApplication.query.count(), 0)


if __name__ == "__main__":
    unittest.main()

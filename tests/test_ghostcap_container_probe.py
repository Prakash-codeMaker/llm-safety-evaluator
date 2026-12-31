import json
import tempfile
import unittest
from pathlib import Path

from tools.verify_ghostcap_container_probe import (
    build_host_observation,
    container_errors,
    guest_errors,
    observer_mode,
)


def valid_guest():
    return {
        "schema": "ghostcap-container-guest-result-0.1",
        "uid": 65532,
        "passed": True,
        "checks": {
            "root_mount_is_read_only": True,
            "root_write_is_denied": True,
            "tmpfs_is_writable": True,
            "network_namespace_has_only_loopback": True,
            "outbound_tcp_is_blocked": True,
            "all_linux_capabilities_dropped": True,
            "no_new_privileges_enabled": True,
            "guest_runs_as_unprivileged_uid": True,
        },
    }


IMAGE_DIGEST = "node@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def valid_inspect():
    return [{
        "State": {"Status": "exited", "Running": False, "ExitCode": 0},
        "Config": {
            "User": "65532:65532",
            "Image": IMAGE_DIGEST,
            "Cmd": ["node", "/probe/ghostcap_container_probe.js"],
        },
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Privileged": False,
            "PidMode": "",
            "IpcMode": "private",
            "PidsLimit": 64,
            "Memory": 402653184,
            "MemorySwap": 402653184,
            "NanoCpus": 1000000000,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "Devices": [],
            "DeviceRequests": None,
            "SecurityOpt": ["no-new-privileges:true"],
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=32m,uid=65532,gid=65532,mode=1777"},
        },
        "Mounts": [
            {"Type": "bind", "Destination": "/probe/ghostcap_container_probe.js", "RW": False},
            {"Type": "bind", "Destination": "/evidence", "RW": True},
        ],
    }]

class GhostcapContainerProbeTests(unittest.TestCase):
    def test_valid_guest_assertions(self):
        self.assertEqual(guest_errors(valid_guest()), [])

    def test_network_access_enabled_is_rejected(self):
        guest = valid_guest()
        guest["checks"]["network_namespace_has_only_loopback"] = False
        self.assertTrue(any("network_namespace_has_only_loopback" in x for x in guest_errors(guest)))

    def test_missing_capability_drop_is_rejected(self):
        inspect_data = valid_inspect()
        inspect_data[0]["HostConfig"]["CapDrop"] = []
        self.assertTrue(any("capabilities" in x for x in container_errors(inspect_data, IMAGE_DIGEST, 0)))

    def test_host_observation_passes_with_restricted_guest_and_container(self):
        result = build_host_observation(
            valid_guest(),
            valid_inspect(),
            0,
            "node:24.24.0-bookworm-slim",
            "node@sha256:" + "a" * 64,
            "12345",
            "b" * 40,
        )
        self.assertTrue(result["passed"], result["errors"])

    def test_host_observation_fails_if_network_is_not_disabled(self):
        inspect_data = valid_inspect()
        inspect_data[0]["HostConfig"]["NetworkMode"] = "bridge"
        result = build_host_observation(
            valid_guest(),
            inspect_data,
            0,
            "node:24.24.0-bookworm-slim",
            "node@sha256:" + "a" * 64,
            "12345",
            "b" * 40,
        )
        self.assertFalse(result["passed"])
        self.assertTrue(any("NetworkMode" in x for x in result["errors"]))

    def test_observer_rechecks_hashes_and_policy_from_artifact(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            evidence = root / "evidence"
            evidence.mkdir()
            guest_path = evidence / "guest-result.json"
            inspect_path = evidence / "container-inspect.json"
            observation_path = evidence / "host-observation.json"
            guest_path.write_text(json.dumps(valid_guest()), encoding="utf-8")
            inspect_path.write_text(json.dumps(valid_inspect()), encoding="utf-8")
            from tools.verify_ghostcap_container_probe import sha256_file, write_json

            observation = build_host_observation(
                valid_guest(),
                valid_inspect(),
                0,
                "node:24.24.0-bookworm-slim",
                "node@sha256:" + "a" * 64,
                "12345",
                "b" * 40,
            )
            observation["guest_result_sha256"] = sha256_file(guest_path)
            observation["container_inspect_sha256"] = sha256_file(inspect_path)
            write_json(observation_path, observation)

            class Args:
                evidence_dir = str(evidence)

            self.assertEqual(observer_mode(Args()), 0)

            guest_path.write_text(json.dumps({"tampered": True}), encoding="utf-8")
            self.assertEqual(observer_mode(Args()), 1)


    def test_mutable_image_tag_is_rejected(self):
        inspect_data = valid_inspect()
        inspect_data[0]["Config"]["Image"] = "node:24.24.0-bookworm-slim"
        result = build_host_observation(
            valid_guest(), inspect_data, 0, "node:24.24.0-bookworm-slim",
            IMAGE_DIGEST, "12345", "b" * 40,
        )
        self.assertFalse(result["passed"])
        self.assertTrue(any("Config.Image" in x for x in result["errors"]))

    def test_unexpected_read_only_mount_is_rejected(self):
        inspect_data = valid_inspect()
        inspect_data[0]["Mounts"].append(
            {"Type": "bind", "Destination": "/host-secret", "RW": False}
        )
        errors = container_errors(inspect_data, IMAGE_DIGEST, 0)
        self.assertTrue(any("bind mounts must be exactly" in x for x in errors))


    def test_tmpfs_must_be_configured_in_hostconfig_not_extra_mounts(self):
        inspect_data = valid_inspect()
        inspect_data[0]["Mounts"].append(
            {"Type": "tmpfs", "Destination": "/tmp", "RW": True}
        )
        errors = container_errors(inspect_data, IMAGE_DIGEST, 0)
        self.assertTrue(any("bind mounts must be exactly" in x for x in errors))

    def test_privileged_container_is_rejected(self):
        inspect_data = valid_inspect()
        inspect_data[0]["HostConfig"]["Privileged"] = True
        errors = container_errors(inspect_data, IMAGE_DIGEST, 0)
        self.assertTrue(any("privileged" in x for x in errors))

    def test_executable_tmpfs_is_rejected(self):
        inspect_data = valid_inspect()
        inspect_data[0]["HostConfig"]["Tmpfs"]["/tmp"] = (
            "rw,nosuid,nodev,size=32m,uid=65532,gid=65532,mode=1777"
        )
        errors = container_errors(inspect_data, IMAGE_DIGEST, 0)
        self.assertTrue(any("tmpfs" in x for x in errors))

    def test_running_container_is_rejected(self):
        inspect_data = valid_inspect()
        inspect_data[0]["State"]["Status"] = "running"
        inspect_data[0]["State"]["Running"] = True
        errors = container_errors(inspect_data, IMAGE_DIGEST, 0)
        self.assertTrue(any("stopped" in x for x in errors))

    def test_container_state_exit_code_must_match_guest_exit_code(self):
        inspect_data = valid_inspect()
        inspect_data[0]["State"]["ExitCode"] = 1
        errors = container_errors(inspect_data, IMAGE_DIGEST, 0)
        self.assertTrue(any("exit code" in x for x in errors))


if __name__ == "__main__":
    unittest.main()

"""Tests for batch-based model rotation and per-model LoRA binding."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from comfyui_queue_runner import (
    ComfyUIError,
    apply_model_profile,
    load_model_rotation_config,
    load_model_rotation_state,
    save_model_rotation_state,
    update_model_rotation_state,
    append_filename_prefix_timestamp,
)


def rotation_settings():
    return {
        "sampler": {
            "steps": 4,
            "split_step": 2,
            "cfg": 1.0,
            "sampler_name": "euler",
            "scheduler": "simple",
            "shift": 3,
        },
        "models": {
            "high_unet_name": "default_high.safetensors",
            "low_unet_name": "default_low.safetensors",
            "rotation": {
                "every": 8,
                "profiles": [
                    {
                        "name": "Model 1",
                        "high_unet_name": "m1_high.safetensors",
                        "low_unet_name": "m1_low.safetensors",
                        "sampler": {
                            "steps": 8,
                            "split_step": 2,
                            "cfg": 2.0,
                            "sampler_name": "euler",
                            "scheduler": "simple",
                            "shift": 5,
                        },
                        "lora": {
                            "high": [{"name": "m1_high_lora.safetensors", "strength": 1.0}],
                            "low": [{"name": "m1_low_lora.safetensors", "strength": 0.9}],
                        },
                    },
                    {
                        "name": "Model 2",
                        "high_unet_name": "m2_high.safetensors",
                        "low_unet_name": "m2_low.safetensors",
                        "lora": {
                            "high": [{"name": "m2_required.safetensors", "strength": 0.7}],
                            "low": [],
                        },
                    },
                    {
                        "name": "Model 3",
                        "high_unet_name": "m3_high.safetensors",
                        "low_unet_name": "m3_low.safetensors",
                        "lora": {"high": [], "low": []},
                    },
                ],
            },
        },
        "lora": {"high": [{"name": "global_lora.safetensors"}]},
    }


class ModelRotationTests(unittest.TestCase):
    def test_filename_prefix_appends_profile_name_before_timestamp(self):
        payload = {
            "prompt": {
                "61": {"inputs": {"filename_prefix": "wan/output"}}
            }
        }

        count = append_filename_prefix_timestamp(
            payload, "20261212_125700", "Model 1"
        )

        self.assertEqual(count, 1)
        self.assertEqual(
            payload["prompt"]["61"]["inputs"]["filename_prefix"],
            "wan/output-Model 1-20261212_125700",
        )

    def test_filename_prefix_keeps_profile_name_when_timestamp_is_disabled(self):
        payload = {
            "prompt": {
                "61": {"inputs": {"filename_prefix": "wan/output"}}
            }
        }

        count = append_filename_prefix_timestamp(payload, None, "Model 1")

        self.assertEqual(count, 1)
        self.assertEqual(
            payload["prompt"]["61"]["inputs"]["filename_prefix"],
            "wan/output-Model 1",
        )

    def test_filename_prefix_sanitizes_invalid_windows_characters_in_profile_name(self):
        payload = {
            "prompt": {
                "61": {"inputs": {"filename_prefix": "output"}}
            }
        }

        append_filename_prefix_timestamp(payload, "20261212_125700", "Model: 1")

        self.assertEqual(
            payload["prompt"]["61"]["inputs"]["filename_prefix"],
            "output-Model_ 1-20261212_125700",
        )

    def test_rotation_config_validates_three_profiles_and_batch_size(self):
        rotation = load_model_rotation_config(rotation_settings())
        self.assertEqual(rotation["every"], 8)
        self.assertEqual(
            [profile["name"] for profile in rotation["profiles"]],
            ["Model 1", "Model 2", "Model 3"],
        )

    def test_missing_profile_lora_defaults_to_empty_high_and_low_lists(self):
        settings = rotation_settings()
        del settings["models"]["rotation"]["profiles"][0]["lora"]

        rotation = load_model_rotation_config(settings)
        profile = rotation["profiles"][0]

        self.assertEqual(profile["lora"], {"high": [], "low": []})
        active = apply_model_profile(settings, profile)
        self.assertEqual(active["lora"], {"high": [], "low": []})
        self.assertIn("global_lora.safetensors", str(settings["lora"]))

    def test_null_profile_lora_defaults_to_empty_high_and_low_lists(self):
        settings = rotation_settings()
        settings["models"]["rotation"]["profiles"][0]["lora"] = None

        rotation = load_model_rotation_config(settings)
        self.assertEqual(
            rotation["profiles"][0]["lora"],
            {"high": [], "low": []},
        )

    def test_profile_binds_unets_and_replaces_global_lora(self):
        settings = rotation_settings()
        rotation = load_model_rotation_config(settings)
        active = apply_model_profile(settings, rotation["profiles"][1])

        self.assertEqual(active["models"]["high_unet_name"], "m2_high.safetensors")
        self.assertEqual(active["models"]["low_unet_name"], "m2_low.safetensors")
        self.assertEqual(active["lora"]["high"][0]["name"], "m2_required.safetensors")
        self.assertEqual(active["lora"]["low"], [])
        self.assertNotIn("global_lora.safetensors", str(active["lora"]))
        self.assertEqual(settings["models"]["high_unet_name"], "default_high.safetensors")
        self.assertIn("global_lora.safetensors", str(settings["lora"]))

    def test_profile_sampler_overrides_global_values_without_mutating_settings(self):
        settings = rotation_settings()
        rotation = load_model_rotation_config(settings)
        profile = rotation["profiles"][0]

        self.assertEqual(
            profile["sampler"],
            {
                "steps": 8,
                "split_step": 2,
                "cfg": 2.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "shift": 5,
            },
        )

        active = apply_model_profile(settings, profile)
        self.assertEqual(active["sampler"]["steps"], 8)
        self.assertEqual(active["sampler"]["split_step"], 2)
        self.assertEqual(active["sampler"]["cfg"], 2.0)
        self.assertEqual(active["sampler"]["shift"], 5)
        self.assertEqual(settings["sampler"]["steps"], 4)
        self.assertEqual(settings["sampler"]["cfg"], 1.0)

    def test_profile_without_sampler_inherits_global_settings(self):
        settings = rotation_settings()
        rotation = load_model_rotation_config(settings)
        profile = rotation["profiles"][1]

        self.assertEqual(profile["sampler"], {})
        active = apply_model_profile(settings, profile)
        self.assertEqual(active["sampler"], settings["sampler"])

    def test_profile_sampler_rejects_split_step_at_or_above_steps(self):
        settings = rotation_settings()
        settings["models"]["rotation"]["profiles"][0]["sampler"] = {
            "steps": 8,
            "split_step": 8,
        }
        with self.assertRaises(ComfyUIError):
            load_model_rotation_config(settings)

    def test_state_is_saved_and_loaded(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "model_rotation_state.json"
            state = {
                "config_signature": "sig",
                "current_profile": "Model 1",
                "completed_in_batch": 3,
                "pending_prompt_id": "prompt-123",
            }
            save_model_rotation_state(path, state)
            self.assertEqual(load_model_rotation_state(path), state)

    def test_successful_eighth_job_rotates_to_a_different_model(self):
        rotation = load_model_rotation_config(rotation_settings())
        first = rotation["profiles"][0]
        state = {
            "config_signature": rotation["signature"],
            "current_profile": first["name"],
            "completed_in_batch": 7,
            "pending_prompt_id": "prompt-8",
        }
        with patch("comfyui_queue_runner.prompt_finished_successfully", return_value=True):
            updated, selected = update_model_rotation_state(state, rotation, "http://unused")

        self.assertNotEqual(selected["name"], first["name"])
        self.assertEqual(updated["completed_in_batch"], 0)
        self.assertIsNone(updated["pending_prompt_id"])

    def test_failed_job_does_not_increment_batch_or_rotate(self):
        rotation = load_model_rotation_config(rotation_settings())
        profile = rotation["profiles"][0]
        state = {
            "config_signature": rotation["signature"],
            "current_profile": profile["name"],
            "completed_in_batch": 4,
            "pending_prompt_id": "prompt-failed",
        }
        with patch("comfyui_queue_runner.prompt_finished_successfully", return_value=False):
            updated, selected = update_model_rotation_state(state, rotation, "http://unused")

        self.assertEqual(selected["name"], profile["name"])
        self.assertEqual(updated["completed_in_batch"], 4)
        self.assertIsNone(updated["pending_prompt_id"])

    def test_configuration_change_resets_batch_progress(self):
        rotation = load_model_rotation_config(rotation_settings())
        old_state = {
            "config_signature": "old-signature",
            "current_profile": "Model 1",
            "completed_in_batch": 6,
            "pending_prompt_id": "old-prompt",
        }
        with patch("comfyui_queue_runner.prompt_finished_successfully") as history:
            updated, selected = update_model_rotation_state(old_state, rotation, "http://unused")
        history.assert_not_called()
        self.assertEqual(updated["completed_in_batch"], 0)
        self.assertIsNone(updated["pending_prompt_id"])
        self.assertIn(selected["name"], {"Model 1", "Model 2", "Model 3"})


if __name__ == "__main__":
    unittest.main()

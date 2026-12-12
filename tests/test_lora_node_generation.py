"""Unit tests for optional and automatically generated LoRA nodes."""

import copy
import unittest
from pathlib import Path

from comfyui_queue_runner import ComfyUIError, apply_settings


def base_settings(**overrides):
    settings = {
        "node_ids": {"unet_high": "unet_H", "unet_low": "unet_L"},
        "input": {},
        "resolution": {},
        "video": {},
        "sampler": {},
        "models": {},
        "output": {},
        "seed": {},
        "prompts": {},
    }
    settings.update(overrides)
    return settings


def sample_payload():
    return {
        "prompt": {
            "unet_H": {"class_type": "UNETLoader", "inputs": {}},
            "unet_L": {"class_type": "UNETLoader", "inputs": {}},
            "consumer_H": {
                "class_type": "ModelSamplingSD3",
                "inputs": {"model": ["unet_H", 0]},
            },
            "consumer_L": {
                "class_type": "ModelSamplingSD3",
                "inputs": {"model": ["unet_L", 0]},
            },
        }
    }


class LoraNodeGenerationTests(unittest.TestCase):
    def apply_config(self, payload, settings):
        return apply_settings(payload, settings, Path("."))

    def test_lora_section_can_be_omitted(self):
        payload = sample_payload()
        original = copy.deepcopy(payload)
        self.apply_config(payload, base_settings())
        self.assertEqual(payload, original)

    def test_null_or_empty_lora_section_is_a_no_op(self):
        for lora_value in (None, {}, {"high": [], "low": []}):
            with self.subTest(lora=lora_value):
                payload = sample_payload()
                original = copy.deepcopy(payload)
                self.apply_config(payload, base_settings(lora=lora_value))
                self.assertEqual(payload, original)

    def test_textual_node_ids_are_supported_and_connected(self):
        payload = sample_payload()
        settings = base_settings(
            lora={"high": [{"node_id": "High_LoRA_A", "name": "high.safetensors"}]}
        )
        self.apply_config(payload, settings)
        graph = payload["prompt"]
        self.assertEqual(
            graph["High_LoRA_A"]["inputs"]["model"], ["unet_H", 0]
        )
        self.assertEqual(
            graph["consumer_H"]["inputs"]["model"], ["High_LoRA_A", 0]
        )
        self.assertNotIn("lora", graph["unet_L"])

    def test_missing_id_is_generated_without_stealing_reserved_id(self):
        payload = sample_payload()
        payload["prompt"]["8"] = {"class_type": "OtherNode", "inputs": {}}
        settings = base_settings(
            lora={
                "high": [{"name": "high.safetensors"}],
                "low": [{"node_id": "9", "name": "low.safetensors"}],
            }
        )
        self.apply_config(payload, settings)
        graph = payload["prompt"]
        self.assertIn("10", graph)
        self.assertIn("9", graph)
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["10", 0])
        self.assertEqual(graph["consumer_L"]["inputs"]["model"], ["9", 0])

    def test_duplicate_text_or_numeric_ids_across_tiers_are_rejected(self):
        for duplicate in ("shared", "91"):
            with self.subTest(node_id=duplicate):
                payload = sample_payload()
                settings = base_settings(
                    lora={
                        "high": [{"node_id": duplicate, "name": "high.safetensors"}],
                        "low": [{"node_id": duplicate, "name": "low.safetensors"}],
                    }
                )
                with self.assertRaises(ComfyUIError):
                    self.apply_config(payload, settings)

    def test_explicit_existing_lora_node_is_reused(self):
        payload = sample_payload()
        payload["prompt"]["existing-A"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["unet_H", 0], "lora_name": "old.safetensors", "strength_model": 0.1},
        }
        settings = base_settings(
            lora={"high": [{"node_id": "existing-A", "name": "new.safetensors", "strength": 0.7}]}
        )
        self.apply_config(payload, settings)
        self.assertEqual(payload["prompt"]["existing-A"]["inputs"]["lora_name"], "new.safetensors")
        self.assertEqual(payload["prompt"]["consumer_H"]["inputs"]["model"], ["existing-A", 0])


if __name__ == "__main__":
    unittest.main()

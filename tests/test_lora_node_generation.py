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


def add_lora_chain(graph, unet_id, node_ids, tier):
    previous = unet_id
    for index, node_id in enumerate(node_ids):
        graph[node_id] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": [previous, 0],
                "lora_name": f"{tier}_{index}.safetensors",
                "strength_model": 1.0,
            },
        }
        previous = node_id
    return previous


class LoraNodeGenerationTests(unittest.TestCase):
    def apply_config(self, payload, settings):
        return apply_settings(payload, settings, Path("."))

    def test_omitted_lora_section_removes_existing_high_and_low_chains(self):
        payload = sample_payload()
        graph = payload["prompt"]
        add_lora_chain(graph, "unet_H", ["91", "High_LoRA_B"], "high")
        add_lora_chain(graph, "unet_L", ["92", "Low_LoRA_B"], "low")
        graph["unrelated_lora"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["unrelated_model", 0], "lora_name": "other.safetensors", "strength_model": 1.0},
        }

        self.apply_config(payload, base_settings())

        self.assertNotIn("91", graph)
        self.assertNotIn("High_LoRA_B", graph)
        self.assertNotIn("92", graph)
        self.assertNotIn("Low_LoRA_B", graph)
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["unet_H", 0])
        self.assertEqual(graph["consumer_L"]["inputs"]["model"], ["unet_L", 0])
        self.assertIn("unrelated_lora", graph)

    def test_null_or_empty_lora_section_removes_existing_chains(self):
        for lora_value in (None, {}, {"high": [], "low": []}):
            with self.subTest(lora=lora_value):
                payload = sample_payload()
                graph = payload["prompt"]
                add_lora_chain(graph, "unet_H", ["old_H"], "high")
                add_lora_chain(graph, "unet_L", ["old_L"], "low")

                self.apply_config(payload, base_settings(lora=lora_value))

                self.assertNotIn("old_H", graph)
                self.assertNotIn("old_L", graph)
                self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["unet_H", 0])
                self.assertEqual(graph["consumer_L"]["inputs"]["model"], ["unet_L", 0])

    def test_empty_high_removes_only_high_while_low_can_be_rebuilt(self):
        payload = sample_payload()
        graph = payload["prompt"]
        add_lora_chain(graph, "unet_H", ["old_H"], "high")
        add_lora_chain(graph, "unet_L", ["old_L"], "low")

        self.apply_config(
            payload,
            base_settings(
                lora={"high": [], "low": [{"node_id": "new_L", "name": "new_low.safetensors"}]}
            ),
        )

        self.assertNotIn("old_H", graph)
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["unet_H", 0])
        self.assertNotIn("old_L", graph)
        self.assertEqual(graph["new_L"]["inputs"]["model"], ["unet_L", 0])
        self.assertEqual(graph["consumer_L"]["inputs"]["model"], ["new_L", 0])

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
        self.assertEqual(graph["consumer_L"]["inputs"]["model"], ["unet_L", 0])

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

    def test_removal_bypasses_intermediate_model_wrapper(self):
        payload = sample_payload()
        graph = payload["prompt"]
        graph["wrapper_H"] = {
            "class_type": "ModelSamplingSD3",
            "inputs": {"model": ["unet_H", 0]},
        }
        graph["old_LoRA"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["wrapper_H", 0], "lora_name": "old.safetensors", "strength_model": 1.0},
        }
        graph["consumer_H"]["inputs"]["model"] = ["old_LoRA", 0]

        self.apply_config(payload, base_settings())

        self.assertNotIn("old_LoRA", graph)
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["wrapper_H", 0])


    def test_configured_chain_replaces_old_connected_lora_nodes(self):
        payload = sample_payload()
        graph = payload["prompt"]
        add_lora_chain(graph, "unet_H", ["old_H1", "old_H2"], "high")
        graph["consumer_H"]["inputs"]["model"] = ["old_H2", 0]

        self.apply_config(
            payload,
            base_settings(
                lora={"high": [{"node_id": "new_H", "name": "new_high.safetensors"}]}
            ),
        )

        self.assertNotIn("old_H1", graph)
        self.assertNotIn("old_H2", graph)
        self.assertEqual(graph["new_H"]["inputs"]["model"], ["unet_H", 0])
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["new_H", 0])


    def test_legacy_strength_can_override_first_node_of_new_list(self):
        payload = sample_payload()
        settings = base_settings(
            node_ids={
                "unet_high": "unet_H",
                "unet_low": "unet_L",
                "lora_high": "legacy_H",
            },
            lora={
                "high": [{"node_id": "named_H", "name": "high.safetensors", "strength": 1.0}],
                "high_strength": 0.35,
            },
        )
        self.apply_config(payload, settings)
        self.assertEqual(
            payload["prompt"]["named_H"]["inputs"]["strength_model"], 0.35
        )

    def test_legacy_strength_keeps_legacy_lora_node(self):
        payload = sample_payload()
        graph = payload["prompt"]
        graph["91"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["unet_H", 0], "lora_name": "old.safetensors", "strength_model": 0.2},
        }
        graph["consumer_H"]["inputs"]["model"] = ["91", 0]
        settings = base_settings(
            node_ids={"unet_high": "unet_H", "unet_low": "unet_L", "lora_high": "91"},
            lora={"high_strength": 0.75},
        )
        self.apply_config(payload, settings)
        self.assertIn("91", graph)
        self.assertEqual(graph["91"]["inputs"]["strength_model"], 0.75)
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["91", 0])


if __name__ == "__main__":
    unittest.main()

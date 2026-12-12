"""Unit tests for optional and automatically generated LoRA nodes."""

import copy
import unittest
from pathlib import Path

import yaml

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
                lora={"high": [], "low": [{"name": "new_low.safetensors"}]}
            ),
        )

        self.assertNotIn("old_H", graph)
        self.assertEqual(graph["consumer_H"]["inputs"]["model"], ["unet_H", 0])
        self.assertNotIn("old_L", graph)
        generated_low_id = graph["consumer_L"]["inputs"]["model"][0]
        self.assertEqual(graph[generated_low_id]["inputs"]["model"], ["unet_L", 0])
        self.assertEqual(graph[generated_low_id]["inputs"]["lora_name"], "new_low.safetensors")

    def test_node_ids_are_automatically_generated_for_each_entry(self):
        payload = sample_payload()
        graph = payload["prompt"]
        graph["8"] = {"class_type": "OtherNode", "inputs": {}}
        settings = base_settings(
            lora={
                "high": [
                    {"name": "high1.safetensors"},
                    {"name": "high2.safetensors"},
                ],
                "low": [{"name": "low1.safetensors"}],
            }
        )
        self.apply_config(payload, settings)

        high2_id = graph["consumer_H"]["inputs"]["model"][0]
        high1_id = graph[high2_id]["inputs"]["model"][0]
        low1_id = graph["consumer_L"]["inputs"]["model"][0]
        self.assertEqual(high1_id, "9")
        self.assertEqual(high2_id, "10")
        self.assertEqual(low1_id, "11")
        self.assertEqual(graph[high1_id]["inputs"]["lora_name"], "high1.safetensors")
        self.assertEqual(graph[high2_id]["inputs"]["lora_name"], "high2.safetensors")
        self.assertEqual(graph[low1_id]["inputs"]["lora_name"], "low1.safetensors")


    def test_sample_settings_yaml_is_valid_and_hides_lora_node_ids(self):
        settings_path = Path(__file__).resolve().parents[1] / "settings.yaml"
        settings = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
        self.assertIsInstance(settings, dict)
        self.assertNotIn("lora_high", settings.get("node_ids", {}))
        self.assertNotIn("lora_low", settings.get("node_ids", {}))
        for tier in ("high", "low"):
            for entry in settings["lora"][tier]:
                self.assertEqual(set(entry), {"name", "strength"})
                self.assertIsInstance(entry["name"], str)
                self.assertIsInstance(entry["strength"], (int, float))

    def test_old_node_id_fields_are_ignored(self):
        payload = sample_payload()
        settings = base_settings(
            lora={
                "high": [{"node_id": "user_does_not_manage_this", "name": "high.safetensors"}]
            }
        )
        self.apply_config(payload, settings)
        graph = payload["prompt"]
        generated_id = graph["consumer_H"]["inputs"]["model"][0]
        self.assertNotEqual(generated_id, "user_does_not_manage_this")
        self.assertEqual(graph[generated_id]["inputs"]["lora_name"], "high.safetensors")

    def test_existing_lora_node_is_replaced_by_generated_node(self):
        payload = sample_payload()
        graph = payload["prompt"]
        graph["old_manual_id"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["unet_H", 0], "lora_name": "old.safetensors", "strength_model": 0.1},
        }
        graph["consumer_H"]["inputs"]["model"] = ["old_manual_id", 0]
        settings = base_settings(
            lora={"high": [{"name": "new.safetensors", "strength": 0.7}]}
        )
        self.apply_config(payload, settings)
        self.assertNotIn("old_manual_id", graph)
        generated_id = graph["consumer_H"]["inputs"]["model"][0]
        self.assertEqual(graph[generated_id]["inputs"]["lora_name"], "new.safetensors")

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
                lora={"high": [{"name": "new_high.safetensors"}]}
            ),
        )

        self.assertNotIn("old_H1", graph)
        self.assertNotIn("old_H2", graph)
        generated_id = graph["consumer_H"]["inputs"]["model"][0]
        self.assertEqual(graph[generated_id]["inputs"]["model"], ["unet_H", 0])
        self.assertEqual(graph[generated_id]["inputs"]["lora_name"], "new_high.safetensors")

    def test_legacy_strength_can_override_first_node_of_new_list(self):
        payload = sample_payload()
        settings = base_settings(
            lora={
                "high": [{"name": "high.safetensors", "strength": 1.0}],
                "high_strength": 0.35,
            },
        )
        self.apply_config(payload, settings)
        generated_id = payload["prompt"]["consumer_H"]["inputs"]["model"][0]
        self.assertEqual(
            payload["prompt"][generated_id]["inputs"]["strength_model"], 0.35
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

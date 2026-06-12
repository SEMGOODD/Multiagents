import os
import json
import importlib.util

PIPELINES_DIR = os.path.join(os.path.dirname(__file__), "pipelines")
REGISTRY = {}

def load_pipelines():
    """Scanne le dossier et peuple le REGISTRY."""
    for item in os.listdir(PIPELINES_DIR):
        item_path = os.path.join(PIPELINES_DIR, item)
        if os.path.isdir(item_path):
            manifest_path = os.path.join(item_path, "manifest.json")
            if os.path.exists(manifest_path):
                with open(manifest_path, "r") as f:
                    manifest = json.load(f)
                
                # Récupération de la fonction d'entrée
                module_file, func_name = manifest["entry_point"].split(":")
                module_path = os.path.join(item_path, module_file)
                spec = importlib.util.spec_from_file_location(f"pipeline_{item}", module_path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                
                manifest["entry_func"] = getattr(module, func_name)
                REGISTRY[manifest["id"]] = manifest

load_pipelines()
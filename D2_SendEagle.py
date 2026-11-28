import json
import os
import numpy as np
import base64
from pathlib import Path
from typing import Dict, List, Optional, Literal

import yaml
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from datetime import datetime

import folder_paths

from .modules.util import util
from .modules.eagle_api import EagleAPI
from .modules.params_extractor import ParamsExtractor

from .my_types import TNodeParams, TGenInfo, D2_TD2Pipe

FORCE_WRITE_PROMPT = False

# 自動判定で使う送信先の候補 (eagle_server_url を "auto" にしたときに読む)
SERVERS_FILE = Path(__file__).resolve().parent / "eagle_servers.yaml"

MIME_TYPES = {
    "webp": "image/webp",
    "jpeg": "image/jpeg",
    "png": "image/png",
}

LOG_PREFIX = "[D2 Send Eagle]"


class D2_SendEagle:
    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.type = "output"
        self.output_folder = ""
        self.subfolder_name = ""
        self.eagle_api: EagleAPI = EagleAPI()

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),

                # "auto" (または空欄) なら eagle_servers.yaml から自動判定
                # URLを入れた場合はその値を優先 (従来どおり)
                "eagle_server_url": ("STRING", {"default": "auto"}),
                "eagle_port": ("INT", {"default": 41595, "min": 1, "max": 65535}),
                "eagle_token": ("STRING", {"default": ""}),

                "format": (["webp", "png", "jpeg"],),
                "lossless_webp": (
                    "BOOLEAN",
                    {"default": True, "label_on": "lossless", "label_off": "lossy"},
                ),
                "compression": (
                    "INT",
                    {"default": 90, "min": 1, "max": 100, "step": 1},
                ),
                "save_tags": ([
                    "None",
                    "Prompt + Checkpoint",
                    "Prompt",
                    "Checkpoint",
                ],),
                "filename_template": (
                    "STRING",
                    {"multiline": False, "default": "{model}-{seed}"},
                ),
                "eagle_folder": (
                    "STRING",
                    {"default": ""}
                ),
                "preview": (
                    "BOOLEAN",
                    {"default": True, "label_on": "ON", "label_off": "OFF"},
                ),
            },
            "optional": {
                "positive": (
                    "STRING",
                    {"forceInput": True, "multiline": True},
                ),
                "negative": (
                    "STRING",
                    {"forceInput": True, "multiline": True},
                ),
                "memo_text": (
                    "STRING",
                    {"multiline": True},
                ),
                "d2_pipe": ("D2_TD2Pipe",),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    RETURN_TYPES = ("STRING", "STRING", "IMAGE")
    RETURN_NAMES = ("positive", "negative", "IMAGE", )
    FUNCTION = "add_item"
    OUTPUT_NODE = True
    CATEGORY = "D2"

    def add_item(
        self,
        images,
        eagle_server_url="auto",
        eagle_port=41595,
        eagle_token="",
        format="webp",
        lossless_webp=False,
        save_tags="None",
        filename_template="{model}-{width}-{height}-{seed}",
        eagle_folder="",
        compression=80,
        positive="",
        negative="",
        preview=True,
        memo_text="",
        d2_pipe: Optional[D2_TD2Pipe] = None,
        prompt: Optional[Dict] = None,
        extra_pnginfo: Optional[Dict] = None,
    ):
        # 送信先の決定 (バッチごとに1回)
        send_to_eagle = self._resolve_eagle_target(eagle_server_url, eagle_port, eagle_token)

        self.output_folder, self.subfolder_name = self.get_output_folder()

        results = list()
        params = TNodeParams(
            format=format,
            lossless_webp=lossless_webp,
            save_tags=save_tags,
            filename_template=filename_template,
            eagle_folder=eagle_folder,
            compression=compression,
            positive=self.__class__.get_prompt_value("positive", positive, d2_pipe),
            negative=self.__class__.get_prompt_value("negative", negative, d2_pipe),
            memo_text=memo_text,
            prompt=prompt,
            extra_pnginfo=extra_pnginfo,
        )

        for image in images:
            results.append(self.create_image_object(image, params, d2_pipe, send_to_eagle))

        if preview:
            return {
                "ui": {"images": results},
                "result": (params["positive"], params["negative"], images,)
            }

        return {
            "result": (params["positive"], params["negative"], images,)
        }

    # #########################################
    # 送信先を決める
    # 送信できる相手がいれば True、いなければ False (ローカル保存のみ)
    def _resolve_eagle_target(self, server_url: str, port: int, token: str) -> bool:
        url = (server_url or "").strip()

        # URL指定あり: 従来どおりその値を使う
        if url and url.lower() != "auto":
            self.eagle_api.set_server_url(url, port, token)
            return True

        # 自動判定
        servers = self._load_servers()
        if not servers:
            print(f"{LOG_PREFIX} {SERVERS_FILE.name} に送信先がありません。Eagleへの送信をスキップします。")
            return False

        alive = EagleAPI.detect_servers(servers)
        if not alive:
            print(f"{LOG_PREFIX} 起動中のEagleが見つかりません。画像はローカル保存のみ行います。")
            return False

        if len(alive) > 1:
            names = ", ".join(s["name"] for s in alive)
            print(
                f"{LOG_PREFIX} 警告: 複数のEagleが応答しました ({names})。"
                "同じライブラリを同時に開いていないか確認してください。"
                f"先頭の {alive[0]['name']} に送信します。"
            )

        target = alive[0]
        self.eagle_api.set_server(target["url"], target["token"])
        print(f"{LOG_PREFIX} 送信先: {target['name']}")
        return True

    @staticmethod
    def _load_servers() -> List[Dict]:
        if not SERVERS_FILE.exists():
            return []
        try:
            with open(SERVERS_FILE, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            servers = data.get("servers") or []
            return [s for s in servers if isinstance(s, dict) and s.get("url")]
        except (OSError, yaml.YAMLError, AttributeError) as e:
            print(f"{LOG_PREFIX} {SERVERS_FILE.name} の読み込みに失敗しました: {e}")
            return []

    @classmethod
    def get_prompt_value(cls, mode: Literal["positive", "negative"], value: Optional[str], d2_pipe: Optional[D2_TD2Pipe]) -> str:
        if value:
            return value
        if d2_pipe is not None and getattr(d2_pipe, mode) is not None:
            return getattr(d2_pipe, mode)
        return ""

    def create_image_object(self, image, params: TNodeParams, d2_pipe: D2_TD2Pipe | None, send_to_eagle: bool = True) -> dict:
        normalized_pixels = 255.0 * image.cpu().numpy()
        img = Image.fromarray(np.clip(normalized_pixels, 0, 255).astype(np.uint8))

        paramsExtractor = self.create_generate_params(img, params, d2_pipe)
        gen_info = paramsExtractor.gen_info
        formated_info = paramsExtractor.format_info(params["memo_text"])

        # ローカル保存は常に行う
        file_name, file_full_path = self.save_image(img, params, gen_info, formated_info)

        if send_to_eagle:
            self._send_to_eagle(file_name, file_full_path, params, gen_info, formated_info)

        return {
            "filename": file_name, "subfolder": self.subfolder_name, "type": self.type
        }

    # #########################################
    # Eagleへ送信
    # 失敗してもワークフローは止めない (ローカル保存済みなので後から取り込める)
    def _send_to_eagle(self, file_name: str, file_full_path: str, params: TNodeParams, gen_info: TGenInfo, formated_info: str):
        try:
            folder_id = self.eagle_api.find_or_create_folder(params["eagle_folder"])

            # 保存済みファイルをそのまま送る (再エンコードしない)
            with open(file_full_path, "rb") as f:
                img_str = base64.b64encode(f.read()).decode("utf-8")
            mime_type = MIME_TYPES.get(params["format"], "image/png")

            item = {
                "url": f"data:{mime_type};base64,{img_str}",
                "name": file_name,
                "annotation": formated_info,
                "tags": self.get_tags(params, gen_info),
            }

            ret = self.eagle_api.add_item_from_url(data=item, folder_id=folder_id)
            if not isinstance(ret, dict) or ret.get("status") != "success":
                print(f"{LOG_PREFIX} Eagleが送信を受け付けませんでした: {file_name}")

        except Exception as e:
            print(f"{LOG_PREFIX} Eagleへの送信に失敗しました ({type(e).__name__}): {file_name}")
            print(f"{LOG_PREFIX} ローカル保存先: {file_full_path}")

    def get_tags(self, params: TNodeParams, gen_info: TGenInfo) -> list:
        if params["save_tags"] == "Prompt + Checkpoint":
            return [*util.get_prompt_tags(gen_info["positive"]), gen_info["model_name"]]
        elif params["save_tags"] == "Prompt":
            return util.get_prompt_tags(gen_info["positive"])
        elif params["save_tags"] == "Checkpoint":
            return [gen_info["model_name"]]
        return []

    def save_image(self, img, params: TNodeParams, gen_info: TGenInfo, formated_info: str):
        file_name = ""
        file_full_path = ""

        if params["format"] == "webp":
            file_name = self.get_filename(params["filename_template"], 'webp', gen_info)
            file_full_path = os.path.join(self.output_folder, file_name)
            exif = util.get_exif_from_prompt(img, formated_info, params["extra_pnginfo"], params["prompt"])
            img.save(
                file_full_path,
                quality=params["compression"],
                exif=exif,
                lossless=params["lossless_webp"],
            )
        elif params["format"] == "jpeg":
            file_name = self.get_filename(params["filename_template"], 'jpeg', gen_info)
            file_full_path = os.path.join(self.output_folder, file_name)
            exif = util.get_exif_from_prompt(img, formated_info, params["extra_pnginfo"], params["prompt"])
            img.save(
                file_full_path,
                quality=params["compression"],
                optimize=True,
                exif=exif,
            )
        else:
            file_name = self.get_filename(params["filename_template"], 'png', gen_info)
            file_full_path = os.path.join(self.output_folder, file_name)
            metadata = PngInfo()
            if params["prompt"] is not None:
                metadata.add_text("prompt", json.dumps(params["prompt"]))
            if params["extra_pnginfo"] is not None:
                for x in params["extra_pnginfo"]:
                    metadata.add_text(x, json.dumps(params["extra_pnginfo"][x]))
            img.save(file_full_path, pnginfo=metadata, compress_level=4)

        return file_name, file_full_path

    def get_output_folder(self):
        subfolder_name = datetime.now().strftime("%Y-%m-%d")
        output_folder = os.path.join(self.output_dir, subfolder_name)
        if not os.path.exists(output_folder):
            os.makedirs(output_folder)
        return output_folder, subfolder_name

    def create_generate_params(self, img, params: TNodeParams, d2_pipe: D2_TD2Pipe | None) -> ParamsExtractor:
        paramsExtractor = ParamsExtractor(params)
        paramsExtractor.gen_info["width"] = img.width
        paramsExtractor.gen_info["height"] = img.height

        if d2_pipe != None:
            if d2_pipe.steps != None:
                paramsExtractor.gen_info["steps"] = d2_pipe.steps
            if d2_pipe.sampler_name:
                paramsExtractor.gen_info["sampler_name"] = d2_pipe.sampler_name
            if d2_pipe.scheduler:
                paramsExtractor.gen_info["scheduler"] = d2_pipe.scheduler
            if d2_pipe.cfg != None:
                paramsExtractor.gen_info["cfg"] = d2_pipe.cfg
            if d2_pipe.seed != None:
                paramsExtractor.gen_info["seed"] = d2_pipe.seed
            if d2_pipe.ckpt_name:
                paramsExtractor.gen_info["model_name"] = d2_pipe.ckpt_name.replace("\\", "__")

        return paramsExtractor

    def get_filename(self, template: str, ext: str, gen_info: TGenInfo) -> str:
        base = template.format(
            width=gen_info["width"],
            height=gen_info["height"],
            model=gen_info["model_name"],
            steps=gen_info["steps"],
            seed=gen_info["seed"],
        )
        return f"{util.get_datetime_str_msec()}-{base}.{ext}"
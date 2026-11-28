from typing import Dict, List, Optional, TypedDict
import os
from typing import Dict, List, Optional, TypedDict
import requests

# (接続タイムアウト, 読み込みタイムアウト) 秒
DEFAULT_TIMEOUT = (3, 60)
def resolve_server_token(server: Dict) -> Optional[str]:
    """token_env があれば環境変数から、なければ token の値を返す。
    token_env が指定されているのに環境変数が未設定/空なら None を返す。"""
    env_name = str(server.get("token_env") or "").strip()
    if env_name:
        value = os.environ.get(env_name, "").strip()
        if not value:
            print(f"[D2 Send Eagle] 環境変数 {env_name} が未設定です "
                  f"(server: {server.get('name')}) - このサーバーをスキップします")
            return None
        return value
    return str(server.get("token") or "").strip()
# 自動判定の問い合わせ用。相手がスリープ中でも長く待たないよう短めにする
PROBE_TIMEOUT = (2, 3)


class FolderInfo(TypedDict):
    id: str
    name: str


class EagleAPI:
    def __init__(self, base_url="http://localhost:41595"):
        self.base_url = base_url
        self.token = ""
        self.folder_list: Optional[List[FolderInfo]] = None

    # #########################################
    # URLの整形 (http:// の補完、末尾スラッシュ除去、ポート付与)
    @staticmethod
    def normalize_url(server_url: str, port: Optional[int] = None) -> str:
        server_url = (server_url or "").strip().rstrip("/")
        if not server_url.startswith(("http://", "https://")):
            server_url = "http://" + server_url
        if port is not None:
            return f"{server_url}:{port}"
        return server_url

    # #########################################
    # 接続先の設定
    # 接続先かトークンが変わったら、フォルダ一覧のキャッシュを捨てる
    def set_server(self, base_url: str, token: str = ""):
        token = (token or "").strip()
        if base_url != self.base_url or token != self.token:
            self.folder_list = None
        self.base_url = base_url
        self.token = token

    # 既存ノードとの互換用 (URL + ポート + トークン)
    def set_server_url(self, server_url: str, port: int, token: str = ""):
        self.set_server(self.normalize_url(server_url, port), token)

    # #########################################
    # 候補の中から、応答したEagleの一覧を返す
    # servers: [{"name": ..., "url": "http://IP:41595", "token": ...or "token_env": "ENV_NAME"}, ...]
    @classmethod
    def detect_servers(cls, servers: List[Dict]) -> List[Dict[str, str]]:
        alive = []
        for server in servers:
            base = cls.normalize_url(str(server.get("url", "")))
            token = resolve_server_token(server)
            if token is None:
                continue
            name = str(server.get("name") or base)
            try:
                response = requests.get(
                    base + "/api/application/info",
                    params={"token": token} if token else None,
                    timeout=PROBE_TIMEOUT,
                )
                response.raise_for_status()
                if response.json().get("status") == "success":
                    alive.append({"name": name, "url": base, "token": token})
            except (requests.RequestException, ValueError):
                pass
        return alive

    # #########################################
    # 画像をEagleに送信 (ローカルパス用)
    def add_item_from_path(self, data, folder_id=None):
        if folder_id:
            data["folderId"] = folder_id
        return self._send_request("/api/item/addFromPath", method="POST", data=data)

    # #########################################
    # 画像をEagleに送信 (Base64 data URL用)
    def add_item_from_url(self, data, folder_id=None):
        if folder_id:
            data["folderId"] = folder_id
        return self._send_request("/api/item/addFromURL", method="POST", data=data)

    # #########################################
    # フォルダ名 or ID で該当フォルダを探してIDを返す
    # 存在しなければ作成してIDを返す
    def find_or_create_folder(self, name_or_id: str) -> str:
        if not name_or_id:
            return ""

        self._ensure_folder_list()

        # 一覧を取得できなかったときは作成しない (同名フォルダの重複作成を防ぐ)
        if self.folder_list is None:
            return ""

        folder = self._find_folder(name_or_id)
        if folder:
            return folder.get("id", "")
        return self._create_folder(name_or_id)

    # #########################################
    # フォルダ名 or ID で該当フォルダを取得
    # 存在しないなら None を返す
    def _find_folder(self, name_or_id: str) -> Optional[FolderInfo]:
        if self.folder_list is not None:
            for folder in self.folder_list:
                if folder["name"] == name_or_id or folder["id"] == name_or_id:
                    return folder
        return None

    # #########################################
    # フォルダを作成
    # 作成できない or 名前指定がなければ "" を返す
    def _create_folder(self, name: str) -> str:
        if not name:
            return ""

        try:
            data = {"folderName": name}
            response = self._send_request("/api/folder/create", method="POST", data=data)
            new_folder_id = response.get("data", {}).get("id", "")

            # フォルダリストを更新
            if new_folder_id and self.folder_list is not None:
                self.folder_list.append({"id": new_folder_id, "name": name})

            return new_folder_id

        except requests.RequestException:
            return ""

    # #########################################
    # Eagle のフォルダID、名前の一覧を取得
    def _ensure_folder_list(self):
        if self.folder_list is None:
            self._get_all_folder_list()

    def _get_all_folder_list(self):
        try:
            result = self._send_request("/api/folder/list")
            self.folder_list = self._extract_id_name_pairs(result["data"])
        except (requests.RequestException, KeyError, TypeError):
            # 失敗はキャッシュしない (次回に再取得する)
            self.folder_list = None

    # #########################################
    # リクエスト送信
    def _send_request(self, endpoint, method="GET", data=None):
        url = self.base_url + endpoint
        params = {"token": self.token} if self.token else None
        headers = {"Content-Type": "application/json"}

        try:
            if method == "GET":
                response = requests.get(
                    url, headers=headers, params=params, timeout=DEFAULT_TIMEOUT
                )
            elif method == "POST":
                response = requests.post(
                    url, headers=headers, params=params, json=data, timeout=DEFAULT_TIMEOUT
                )
            else:
                raise ValueError(f"Unsupported HTTP method: {method}")

            response.raise_for_status()
            return response.json()

        except requests.RequestException as e:
            print(f"[D2 Send Eagle] Eagle request failed: {self._mask(str(e))}")
            raise

    # ログにトークンを出さない
    def _mask(self, text: str) -> str:
        if self.token:
            return text.replace(self.token, "***")
        return text

    # #########################################
    # フォルダリストを作成
    def _extract_id_name_pairs(self, data):
        result = []

        def recursive_extract(item):
            if isinstance(item, dict):
                if "id" in item and "name" in item:
                    result.append({"id": item["id"], "name": item["name"]})
                if "children" in item and isinstance(item["children"], list):
                    for child in item["children"]:
                        recursive_extract(child)
            elif isinstance(item, list):
                for element in item:
                    recursive_extract(element)

        recursive_extract(data)
        return result
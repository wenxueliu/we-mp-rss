import copy
import yaml
import sys
import os
import argparse
from string import Template
from core.print import print_warning, print_error,print_info
from .file import FileCrypto
class Config: 
    config_path=""
    config={}
    _config_cache = None  # 添加缓存变量
    def __init__(self, config_path=None, encrypt=False):
        self.args = self.parse_args()
        self.config_path = config_path or self.args.config

        # 确保目录存在
        if os.path.dirname(self.config_path) != "":
            os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        # 覆盖配置（页面保存的配置写到这里，避免改动 config.yaml 的注释）
        # 具体路径在 get_config 中按数据库位置解析（随 data 卷持久化）
        self.overrides_path = os.getenv("CONFIG_OVERRIDES")
        self._main_config = {}
        self._overrides = {}
        # 加密相关配置
        self.encryption_enabled = encrypt
        self.get_config()
        # 初始化加密设置
        self._init_encryption()
        
    def _init_encryption(self):
        """初始化加密设置"""
        key = os.getenv('ENCRYPTION_KEY', 'store.csol.store.werss')  # 默认密钥
        if self.encryption_enabled:
            try:
                self.crypto = FileCrypto(key)
            except Exception as e:
                print(f"加密初始化失败: {e}")
                self.encryption_enabled = False
    def parse_args(self):
        parser = argparse.ArgumentParser()
        parser.add_argument('-config', help='配置文件', default='config.yaml')
        parser.add_argument('-job', help='启动任务', default=False)
        parser.add_argument('-init', help='初始化数据库,初始化用户', default=False)
        args, _ = parser.parse_known_args()
        return args
    def _encrypt(self, data):
        """加密数据"""
        if not self.encryption_enabled or not hasattr(self, 'crypto'):
            return data
        try:
            if isinstance(data, str):
                return self.crypto.encrypt(data.encode('utf-8')).decode('utf-8')
            return self.crypto.encrypt(data).decode('utf-8')
        except Exception as e:
            print(f"加密失败: {e}")
            return data

    def _decrypt(self, data):
        """解密数据"""
        if not self.encryption_enabled or not hasattr(self, 'crypto'):
            return data
        try:
            if isinstance(data, str):
                return self.crypto.decrypt(data.encode('utf-8')).decode('utf-8')
            return self.crypto.decrypt(data).decode('utf-8')
        except Exception as e:
            print(f"解密失败: {e}")
            return data  # 解密失败返回原始数据

    def save_config(self):
        config_to_save = copy.deepcopy(self._main_config or self.config)
        try:
                # 生成YAML内容
                yaml_content = yaml.dump(config_to_save)
                # 验证YAML格式是否合法
                try:
                    yaml.safe_load(yaml_content)
                except yaml.YAMLError as ye:
                    print_error(f"YAML格式验证失败: {ye}")
                    raise
                # 加密整个YAML内容
                encrypted_content = self._encrypt(yaml_content)
                # 直接写入临时文件，然后重命名（Windows下更安全的替换方式）
                with open(self.config_path, 'w', encoding='utf-8') as f:
                    f.write(encrypted_content)
                self.reload()
             
        except Exception as e:
            print_error(f"保存配置文件失败: {e}")
            raise
    def replace_env_vars(self,data):
            if isinstance(data, dict):
                return {k: self.replace_env_vars(v) for k, v in data.items()}
            elif isinstance(data, list):
                return [self.replace_env_vars(item) for item in data]
            elif isinstance(data, str):
                try:
                    import re
                    # 匹配 ${VAR:-default} 或 ${VAR} 格式
                    pattern = re.compile(r'\$\{([^}:]+)(?::-([^}]*))?\}')
                    def replace_match(match):
                        var_name = match.group(1)
                        default_value = match.group(2)
                        return os.getenv(var_name, default_value) if default_value is not None else os.getenv(var_name, '')
                    return pattern.sub(replace_match, data)
                except:
                    return data
            return data
    def get_config(self):
        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                content = f.read()

                if self.encryption_enabled:
                    try:
                        # 尝试解密整个文件内容
                        decrypted_content = self._decrypt(content)
                        main_config = yaml.safe_load(decrypted_content)
                    except Exception as e:
                        print(f"解密配置文件失败: {e}")
                        sys.exit(1)
                else:
                    main_config = yaml.safe_load(content)

                if main_config is None:
                    main_config = {}

                if not self.overrides_path:
                    self.overrides_path = self._resolve_overrides_path(main_config)

                overrides = self._load_overrides()
                self._main_config = copy.deepcopy(main_config)
                self._overrides = overrides

                config = copy.deepcopy(main_config)
                _merge_dict(config, overrides)
                self.config = config
                self._config = self.replace_env_vars(config)

                return self.config
        except Exception as e:
            print_error(f"加载配置文件 {self.config_path} 错误: {e}")
            # sys.exit(1)

    def _resolve_overrides_path(self, main_config: dict) -> str:
        """覆盖配置默认放在 SQLite 数据文件同目录，随 data 卷持久化"""
        env_path = os.getenv("CONFIG_OVERRIDES")
        if env_path:
            return env_path
        try:
            db_url = str(self.replace_env_vars(main_config).get("db", ""))
        except Exception:
            db_url = ""
        prefix = "sqlite:///"
        if db_url.startswith(prefix):
            db_path = db_url[len(prefix):].split("?", 1)[0]
            db_dir = os.path.dirname(db_path) or "."
            return os.path.join(db_dir, "config.overrides.yaml")
        return os.path.splitext(self.config_path)[0] + ".overrides.yaml"

    def _load_overrides(self) -> dict:
        """读取页面保存的覆盖配置，不存在时返回空 dict"""
        if not os.path.exists(self.overrides_path):
            return {}
        try:
            with open(self.overrides_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict):
                print_warning(f"覆盖配置 {self.overrides_path} 不是字典，已忽略")
                return {}
            return data
        except Exception as e:
            print_error(f"加载覆盖配置 {self.overrides_path} 失败: {e}")
            return {}

    def save_overrides(self):
        """保存覆盖配置并重载"""
        try:
            content = yaml.safe_dump(
                self._overrides, allow_unicode=True, sort_keys=False
            )
            tmp_path = self.overrides_path + ".tmp"
            with open(tmp_path, 'w', encoding='utf-8') as f:
                f.write(content)
            os.replace(tmp_path, self.overrides_path)
            self.reload()
        except Exception as e:
            print_error(f"保存覆盖配置失败: {e}")
            raise

    def set_overrides(self, values: dict):
        """按点分路径写入覆盖配置"""
        for path, value in values.items():
            parts = path.split(".")
            node = self._overrides
            for part in parts[:-1]:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = value
        self.save_overrides()

    def remove_override(self, path: str) -> bool:
        """删除单个覆盖项（含空父级）；返回是否删除"""
        parts = path.split(".")
        stack = []
        node = self._overrides
        for part in parts[:-1]:
            if not isinstance(node, dict) or part not in node:
                return False
            stack.append((node, part))
            node = node[part]
        if not isinstance(node, dict) or parts[-1] not in node:
            return False
        del node[parts[-1]]

        # 清理空的父级，避免留下 recommend: {jev: {}}
        for parent, key in reversed(stack):
            if isinstance(parent.get(key), dict) and not parent[key]:
                del parent[key]
            else:
                break

        if not self._overrides:
            try:
                os.remove(self.overrides_path)
            except FileNotFoundError:
                pass
            self.reload()
            return True
        self.save_overrides()
        return True
    def reload(self):
        self.config=self.get_config()
    def set(self,key,default:any=None):
        self.config[key] = default
        if isinstance(self._main_config, dict):
            self._main_config[key] = default
        self.save_config()
    def __fix(self,v:str):
        if v in ("", "''", '""', None):
            return ""
        try:
            # 尝试转换为布尔值
            if v.lower() in ('true', 'false'):
                return v.lower() == 'true'
            # 尝试转换为整数
            if v.isdigit():
                return int(v)
            # 尝试转换为浮点数
            if '.' in v and all(part.isdigit() for part in v.split('.') if part):
                return float(v)
            return v
        except:
            return v
    def get(self,key,default:any=None):
        _config=self.replace_env_vars(self.config)
        
        # 支持嵌套key访问
        keys = key.split('.') if isinstance(key, str) else [key]
        value = _config
        try:
            for k in keys:
                value = value[k]
            val=self.__fix(value)
            if val is None and default is not None  :
                return default
            else:
                return val
        except (KeyError, TypeError):
            # print_warning("Key {} not found in configuration".format(key))
            pass
        return default 

def _merge_dict(base: dict, override: dict) -> dict:
    """递归合并 override 到 base（就地修改 base）"""
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge_dict(base[key], value)
        else:
            base[key] = value
    return base


cfg=Config()
def set_config(key:str,value:str):
    cfg.set(key,value)
def save_config():
    cfg.save_config()
    
DEBUG=cfg.get("debug",False)
APP_NAME=cfg.get("app_name","we-mp-rss")
from core.base import *
print(f"名称:{APP_NAME}\n版本:{VERSION} API_BASE:{API_BASE}")
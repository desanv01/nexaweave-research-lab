"""
NexaWeave Backend 启动入口
"""

import os
import sys

# 解决 Windows 控制台中文乱码问题：在所有导入之前设置 UTF-8 编码
if sys.platform == 'win32':
    # 设置环境变量确保 Python 使用 UTF-8
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    # 重新配置标准输出流为 UTF-8
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')

# 添加项目根目录到路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_MANAGED_FLAG = '--managed-research-local'
if __name__ in ('__main__', '__mp_main__') and _MANAGED_FLAG in sys.argv[1:]:
    if (sys.argv[1:] != [_MANAGED_FLAG] or os.environ.get('PYTHON_DOTENV_DISABLED') != '1'
            or os.environ.get('FLASK_SKIP_DOTENV') != '1'):
        print('Managed research startup refused', file=sys.stderr)
        sys.exit(1)
    # Spawn replays this file as __mp_main__ before unpickling the target.
    # Avoid importing app or the unverified overlay to install the first guard.
    from pathlib import Path
    from runpy import run_path
    policy = Path(__file__).resolve(strict=True).parent / 'app/services/managed_imports.py'
    run_path(str(policy))['install']()


from app import create_app
from app.config import Config
from app.utils.branding import app_mode


def main():
    """主函数"""
    # 验证配置
    try:
        mode = app_mode(Config, Config)
    except ValueError:
        mode = None
    if mode in {'graphiti_readonly', 'research_local'}:
        errors = Config.validate_readonly()
    elif mode == 'legacy':
        errors = Config.validate()
    else:
        errors = ['Invalid application mode']
    if errors:
        print("配置错误:")
        for err in errors:
            print(f"  - {err}")
        print("\n请检查 .env 文件中的配置")
        sys.exit(1)
    
    if _MANAGED_FLAG in sys.argv[1:]:
        if mode != 'research_local' or sys.argv[1:] != [_MANAGED_FLAG]:
            sys.exit('Managed research startup requires research_local mode')
        try:
            from app.services.managed_research_startup import run_managed
            run_managed(config_class=Config, host=os.environ.get('FLASK_HOST', '127.0.0.1'),
                        port=int(os.environ.get('FLASK_PORT', 5001)))
        except Exception:
            sys.exit('Managed research startup refused')
        return

    # 创建应用
    app = create_app()
    
    # 获取运行配置
    host = os.environ.get('FLASK_HOST', '127.0.0.1' if mode in {'graphiti_readonly', 'research_local'} else '0.0.0.0')
    port = int(os.environ.get('FLASK_PORT', 5001))
    debug = Config.DEBUG
    
    # 启动服务
    app.run(host=host, port=port, debug=debug, threaded=True)


if __name__ == '__main__':
    main()

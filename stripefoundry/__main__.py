"""从命令行运行受检的示例检查点工作流。"""

import argparse
import json
from .demo import CASES

def main():
    parser = argparse.ArgumentParser(description='检查点条带编码与修复示例')
    parser.add_argument('workflow', choices=CASES)
    result = CASES[parser.parse_args().workflow]()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))

if __name__ == '__main__':
    main()

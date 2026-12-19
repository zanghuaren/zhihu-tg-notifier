# Contributing

感谢你考虑为 `zhihu-tg-notifier` 贡献代码！

## 开发环境设置

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints.txt -e ".[dev]"
```

## 项目约定

- **保持架构清晰**：优先保持架构整洁和可维护性，不为假想的旧格式添加多余兜底逻辑。
- **模块化边界**：`src/zhihu_protocol` 必须保持零业务依赖（仅依赖标准库与 `cryptography`），不得导入 `zhihu_bot`。
- **安全约束**：不要在代码、测试或文档中加入真实 Token、手机号、Cookie、代理密码或二进制逆向产物（`.apk` / `.dex` / `.so`）；不要引入任何绕过验证码的逻辑。
- **类型标注**：所有新代码请使用 `from __future__ import annotations` 与完整的类型标注。

## 提交前自检

请确保以下检查全部通过：

```bash
ruff check src tests
ruff format --check src tests
mypy
pytest
```

## Pull Request 清单

- 说明变更动机、影响范围及验证方式。
- 若新增或修改配置项，请同步更新 `.env.example` 与 `README.md`。
- 若修复 Bug 或新增逻辑，请补充相应的单元测试。

## 依赖和构建

`constraints.txt` 固定应用及开发工具的依赖版本。调整依赖后在开发环境更新约束，并通过 Python 3.12 和 3.13 的测试。

```bash
uv pip compile pyproject.toml --extra dev --universal --no-header --no-annotate --upgrade -o constraints.txt
python -m pip install build
python -m build
```

手动触发 Build distribution 或推送版本标签会构建源码包和 wheel，通过安装测试后保存为 GitHub Actions 构件。此流程不会发布到 PyPI。

发布前请核对许可证署名、第三方材料的来源和分发权限，复查 Git 历史、示例及测试样本中的敏感信息。请勿将未脱敏的扫描结果贴到公开 Issue。

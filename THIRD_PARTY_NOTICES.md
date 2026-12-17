# 第三方声明与许可范围

## 项目与公开样例

PinBridge-EDA 为个人独立开源参赛作品，非嘉立创 / EasyEDA 官方出品。主仓代码采用 [MIT License](LICENSE)。核心运行时仅依赖 Python ≥ 3.10 标准库，零第三方运行时依赖。可选构建依赖 `setuptools` 由用户构建环境提供，遵循其自身开源协议。

`examples/01`–`04` 四套公开样例均为本仓库原创或纯手写合成，采用 MIT 许可。**`examples/04_pcb_layout_demo` 使用纯手写合成测试映射，仅作软件功能演示，严禁据此制作实物、打样或通电。**

## 仓外参考工程

以下工程仅作仓外本地对照验证，未将原图或源码拷入主仓，未随本仓分发。

- `rev3-4layer`（`prompt-badge-4layer`）来自 [EasyEDA 参考仓库](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)。当前公开仓库页面未检索到显式 License 文件，不能据此推定 MIT 授权。
- `pix-esp32-p4` 的[原硬件工程](https://oshwhub.com/li-chuang-kai-fa-ban/project_tboybngb)发布在立创开源硬件平台，硬件设计授权以原平台页面为准。[配套 GitHub 固件仓](https://github.com/BitBrow/pix-esp32-p4)采用 MIT License，该许可仅在此说明固件仓的授权。
- 另有 4 批共 27 块陌生公开工程仅用于仓外离线泛化回归测试，未拷入或再分发任何原图与源码片段。版权及相关权利归各自权利人所有。

## 可选软件、服务与公开评测数据

嘉立创EDA专业版客户端（`lceda-pro`）、C 编译器（SDCC / GCC / Clang）及各模型研发厂商和平台的名称与相关权利归各自权利人所有。上述软件与模型服务均未随本仓分发。

[公开评测结果](benchmarks/results/)与 [CLI 验证记录](docs/cli_verification.json)均为脱敏后的可追溯存证。

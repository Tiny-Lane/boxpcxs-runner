# 2026-12-02 验证记录

结果目录：`results/20261202-111640-355`。实际运行使用 10:43 部署的 d3d12_xs.dll，SHA256 `db0a656deffa0bb3dcc0c6c24a1b8fbb621264615f47abd33804c26acf7693e9`。源码 HEAD 已移动到 645203c，且存在其他未提交修改，不能把部署 DLL 测试结果归于当前 HEAD。没有修改主仓库生产代码。

GDKX 261000 VS/PS/CS 转译 3/3，DXIL validation failure 0，PCSH 13876 bytes。两端成功渲染 60 帧。Compute 和 Graphics 离线 host prewarm 返回 0；本次 cold 后观察到 1 个 graphics replay target 被预热并缓存命中；warm 后目录共有 2 个 GPR，不宣称覆盖所有可能 PSO。

| 数据 | PC | Xbox cold | Xbox warm |
|---|---:|---:|---:|
| setup ms |249.263|357.363|282.509|
| frame 0 total ms |2.019|265.991|190.129|
| median ms |0.132|0.279|0.291|
| p95 ms |0.161|0.307|0.449|
| record avg ms |0.016|0.137|0.141|
| submit+wait avg ms |0.120|0.150|0.201|
| pattern bad / 1024 |0|0|0|
| non-sky pixels |147091|147091|147091|

RGB 518400 像素：PC 对 cold/warm 均 518398 完全相同，2 个不同，1 个最大通道误差大于 10，峰值 56，MAE 0.0000675154/255；cold/warm 完全一致。不同像素的原因未确认，不定性为渲染缺陷。帧 0 尽管预热仍高达 190 ms，且稳态 recording 平均约原生 8.8 倍。需要阶段计时确定是何处，不能由此证明特定函数的耗时或直接推广到大型复杂 3D 标题。

## 独立复现的兼容失败（部署 DLL）

1. DEVICE-DEFAULT: `XBOX_DEFAULT_DEVICE hr=0x80070057 version=0x00020004`。官方 GDKX `D3D12XBOX_DEFAULT_SIZE_BYTES` 是 UINT(-1)，用作设备队列/图形与 Compute scratch 默认尺寸；合法显式 4/16/16 MiB 值通过。源码证据 `core/d3d12_xs_exports.cpp:661-705` ValidateAndNormalizeCreateParams 直接以范围/对齐校验拒绝 sentinel。`d3d12_xs_abi.h:92` 布局也需核对 SDK，但布局实际影响未验证，不另立缺陷。复现保留在当前 main.cpp。
2. LIST-RESET: `results/20261202-110751-102`，普通 GDKX CreateCommandList flags=0 创建成功，首次 Reset 冷/热均 C0000005，D3D12Core.dll+0x383A1；原始 exe rva 0x4442 调用 Reset vtable+0x50。源码 `core/d3d12_xs_device.cpp:1051-1112` flags=0 未选择 Scarlett list wrapper，原生列表在 Reset 收到包装 allocator。改用官方 CreateCommandListX 的 DISABLE_AUTOMATIC_KICKOFFS|ENABLE_IB_CHAINING flags 6 后该崩溃消失。修复后须直接恢复普通 SDK API 复测，而非仅依赖 flags 6。
3. CLEAR-COMMITTED: `results/20261202-111003-262`，flags 6 后，普通 committed RTV/DSV 创建成功，但首帧 Close 冷/热返回 0x887A0004，close_fail 日志记录首个失败 ClearRenderTargetView（slot 0x1A0）。源码 `core/d3d12_xs_internal.h` RecordStartupClear → WithClearViewRestoreCommon，`descriptors/descriptor_views.cpp` 拒绝不符合 tag 的 clear view；`core/d3d12_xs_device.cpp` CreateCommittedResourceWithClear 与 CreatePlacedResourceWithClear attachment 标记行为不同。placed RT/DS 资源替代后运行成功。日志未独立打印 tag rejection stage，精确失败分支仍须验证。修复后恢复 committed attachment 进行复测。

## Xbox Voxel Demo 扩展复测（同日）

使用同一份 10:43 部署 DLL，不是最新源码重编译版本。新增 XGameRuntime/XUser 本地登录与生命周期、XMem API、XG layout、独立 V1 title hook，实际回调 marker 已通过。用户 ID 和 gamertag 不输出。

| Mode | GPU 读回错误 / 1024（冷 / 热） | PC 与 Xbox 不同像素 | 冷/热帧中位数 ms |
|---|---:|---:|---:|
| standard | 0 / 0 | 2 | 0.213 / 0.211 |
| uma-buffer | 0 / 0 | 2 | 0.221 / 0.214 |
| uma-linear | 1019 / 1019 | 141265 | 0.225 / 0.223 |
| uma-tiled | 1019 / 1019 | 141265 | 0.224 / 0.218 |
| uma-tiled + explicit COMMON→UAV | 1019 / 1019 | 141265 | 0.228 / 0.212 |

前四组结果目录依次为 `20261202-112553-140`、`20261202-112557-556`、`20261202-112602-064`、`20261202-112606-566`；显式 transition 为 `20261202-112741-605`。两种 UMA texture 全部 1024 个读回值为 0（只有 5 个期望值本来为零），屏幕同样发生确定性颜色偏差。冷与热输出一致，Compute/Gfx prewarm 成功。普通纹理 + UMA buffer 对照通过。故障范围缩小为 UMA texture 的写入/采样/读回路径，而非仅 64KB_S swizzle；确切丢失环节尚未隔离，不能推断所有 UMA 纹理、CPU/GPU 同步或复杂标题光照都有该错误。

新增严格 API 回归模式：`-Mode standard -ApiProbe default-device`（`20261202-112746-066`）冷/热返回 E_INVALIDARG；`standard-list`（`20261202-112748-300`）冷/热退出 0xC0000005；`committed-rt`（`20261202-112750-365`）冷/热 Close 0x887A0004。正常模式通过。所有记录目录仅在本地，不包含在 Git 仓库。

## 2026-12-02 BVH / BCPack / 动态 UMA 扩展

双端 VS/PS/CS 转译 3/3，DXIL validator 0 failures，PCSH 18,976 bytes；Compute/Gfx prewarm 成功。最新测试使用 11:40 后的 build_ninja 构建产物，复制到独立结果目录，SHA256 `70ccaf5f0abb828303009fcf1c8fa75f32e23c642975ed9b51a6602dad8545b6`。不把仍有未提交修改的构建产物等同于 HEAD `8d6f581`；同样的问题也在 10:43 部署 DLL 复现。

### BVH 与反射

2026 个方块、4051 个节点、129632 B。软件 stackless BVH 遍历，1,024 条垂直射线和 1,024 条反射射线与独立 CPU brute-force 参考均零错误。Standard 60 帧最终画面 PC/Xbox 不同 3906/518400 像素（>2:1605，>10:2，最大73，MAE 0.0104353/255）；关闭反射后仍有3906个不同像素，故不能归因于反射。冷/热像素完全一致。运行目录 `20261202-114625-789`、`20261202-114639-928`。不声称实现完整 AAA 光照或硬件 BVH。GDKX 261000 cs_6_5 RayQuery 编译报 AllocateRayQuery unsupported，-noprecompile 同样失败；按用户要求暂停硬件 DXR，编译探针不进入常规构建。不列为兼容层缺陷。

### BCPack

SDK 压缩原始 BC blocks，SDK 解压结果作为 Windows reference。Xbox 使用 DirectStorage memory queue，cache=0、decode=1、neutral=0。六种模式每次实际解码后逐字节一致：

| Codec | BC bytes | Packed bytes | mismatch |
|---|---:|---:|---:|
| BC1 | 32768 | 14188 | 0 |
| BC3 | 65536 | 35582 | 0 |
| BC4 | 32768 | 27393 | 0 |
| BC5 | 65536 | 45715 | 0 |
| BC6H | 65536 | 6676 | 0 |
| BC7 | 65536 | 7842 | 0 |

BC1 实际上传并作为材质采样；其余仅验证解码，不代表全部 GPU 格式和真实压缩流均已验证。未使用 BC2 或缓存占位。

### UMA 动态内容与分配

四种跨页尺寸 4097/65535/65537/2097153 B 的 Windows VirtualAlloc 与 XMemVirtualAlloc 分别报告 8192/65536/69632/2101248 B，D3D allocation info 分别 65536/65536/131072/2162688 B，双端一致。XMem GameUsed delta 与 region 一致，释放后 delta=0；两物理页 131072 B 映射到两个 CPU VA 只计 131072 B，跨页更新零错误。注意这是虚拟区域/兼容层计账及 D3D 需求，不等于实际 GPU+CPU 常驻总量；64K flag 报告4K rounding需区别真实主机内存与 Xbox 逻辑页语义，未用实体主机确认，不单立 bug。

每帧更新前64个 block 的材质（固定整数 float 模式），在 GPU Compute 独立读回。最新 DLL 1000帧/32 dispatches:

| Mode | Ray errors | Reflection errors | Dynamic errors | Pattern errors | Diff pixels |
|---|---:|---:|---:|---:|---:|
| standard |0|0|0|0|14700|
| uma-buffer |0|0|57|0|39860|
| uma-tiled |0|0|57|1020|173396|

失败组前64个值全部等于创建前初始值，非上一帧（只有14个碰巧匹配）；60/600帧旧 DLL dynamic_errors=55，初始匹配64/64。旧 DLL UMA linear 同样全零；新 DLL tiled 1024个值全零（4个期望值本来为零）。区分 CPU alias 正确与 GPU backing stale；疑似注册/刷新路径，尚未隔离具体失败分支。新 DLL 结果目录 `20261202-114644-710`、`20261202-114655-549`、`20261202-114706-607`。

### 性能与空刷新成本

`20261202-114812-113`，standard 2200帧/32次 Compute Dispatch，排除前5帧与最后读回帧。Windows / Xbox warm 中位数 1.357/2.460ms，CPU record 平均 0.071/0.467ms，Compute 录制阶段 0.028/0.381ms，Graphics 0.013/0.044ms，submit+wait 1.294/2.004ms。首帧录制0.949/172.677ms，PSO 预热完成仍有明显首次开销。

内部 telemetry 为截至2048次 Close 的累计快照（非全部2200帧），65504 dispatches，compute739.16ms，tblUma485.54ms（65.7%），nativeRec37.27ms，udResolve15.26ms，uavShadow4.65ms；133055 table scans、bufSrvs=0、refresh calls=0、实际 upload=0，raw matDecode=0、pool totalAllocCount=0、aliasTwinCopied=0、csSkipped=0。标准非 UMA table 的重复扫描存在实际 CPU 成本；不是所有485.54ms都能删除。优化须依据已解析 descriptor provenance、registry/mirror epoch 与生命周期证明无 UMA 范围才负缓存或早返回，绝不能重引入忽略 CPU dirty 的上层 memo。保留动态 UMA 验证与负对照。首次录制耗时未进一步定位；内部 GPU timestamp 缺失，submit+wait 不是纯 GPU 时间。

## 2026-12-02 Hook 与实测记录扩展

同仓库完成 CPU ISA/XMem/FFX/streaming/display hooks、实际 XMem/XCRDAPI audit rings CSV、实际 title PID 进程采样、连续 telemetry timeline、逐帧 CSV、阶段截图和 JSON/Markdown 报告。标准 60 帧 `20261202-120105-468` 全阶段退出0；`20261202-120131-788` SDK CreateCommittedResourceX + ALLOW_DISPLAY 实际回调分配 2,490,368 B，冷/热通过。CPU ISA callback 有效，零 patch（没有需要修补的指令）；FFX 查询960×540、mode Off，非 FSR dispatch。XMem 审计5条、DirectStorage审计6条，正常关闭无覆盖。

`20261202-120136-710`（较新 DLL）-StreamingHook：64 MiB 双 VA 保留区域、2个物理页，实际使用 GPU alias VA 绑定 block buffer；发布表1024项，XMem审计10条，GPU 动态材质仍55/1024错误、64/64初始值；宿主 streaming query 未触发（stream_queries=0），仅证明注册和映射，不证明 host 使用 page table。不另立未确认缺陷，关联 DEMO-UMA-02。冷/热失败仍保存完整报告。

`20261202-120348-014`：较新 DLL 2200帧/32 dispatch，截图550/1100/1650与末帧；每端2191个计时样本，全部 correctness通过。实际 child PID 与 telemetry PID 一致；25次 Xbox cold/warm 内存样本，Windows 12次。采样峰值 private bytes PC 110563328 / cold 362983424 / warm 318160896；不是总GPU residency或已证明的冗余。此前直接采样 launcher PID 的数据不用于比较。热运行 compute 722.29ms、tblUma472.13ms、133055表扫描、0 buffer SRV、0 refresh，再次验证 DEMO-PERF-01。三个 capture checkpoint 不纳入计时；热 median 2.471ms、PC 1.231ms，包含监测配置的差异，不直接与未开启审计的早期运行混算。未重新编译主仓库，沿用同一较新 DLL hash。硬件DXR仍暂停。

## 2026-12-02 12:24 后 UMA 回归验收

BoxPCXS `d6f5b37` 补齐普通 shader-visible heap 镜像及 lazy SRV/UAV 同步签名。实际被测 DLL SHA256 `81c8710e986439c1500c167971b7bbcb079480dcdab106d4e2f424c5c1dd0332`（12:24 build_ninja，仍含其他工作区修改；不是干净 HEAD 或部署 bin）。Demo 增加 final stdout flush，runner 要求零错误 BVH_CHECK、PATTERN_CHECK、指定帧数 RESULT 与截图；不再仅凭零退出通过。

60帧 standard/uma-buffer/uma-linear/uma-tiled 全部通过，目录依次 `20261202-122434-047`、`20261202-122438-943`、`20261202-122444-180`、`20261202-122449-530`。1000帧/32 dispatch 三种 UMA 模式冷/热均零错误，最终画面 hash 一致 `0c211e9c6c78eb76`；目录 `20261202-122532-857`、`20261202-122544-235`、`20261202-122555-877`。StreamingHook 与 UmaInitialCommon 60帧同样通过（`20261202-122607-451`、`20261202-122613-085`）。原有 PC/Xbox 像素差异不等于 UMA 错误。DEMO-UMA-01/02 在上述覆盖范围通过。

Standard 2200帧/32 dispatch `20261202-122744-345`，全部阶段通过；warm telemetry: 65504 dispatch, compute328.24ms, tblUma24.80ms, tbl.scans67551, bufSrvs135102, refresh calls0。相较 `20261202-120348-014` 的472.13ms/133055，明显改善；两次截图配置略有不同，未做严格重复配对。warm median2.189ms、record avg0.263ms，PC1.231ms/0.052ms。DEMO-PERF-01 剩余成本待分析，不声称完全消除。

## 2026-12-02 独立测试层迁移、三项 API 探针与前台纯 UMA 纹理渲染验收

`xbox-voxel-demo` 已将运行监控、图像比对与报告生成剥离至本独立运行/测试引擎 [Tiny-Lane/boxpcxs-runner](https://github.com/Tiny-Lane/boxpcxs-runner)，并将 Demo 专属的运行适配、Title Hooks 与 `runner-manifest.json` 独立至 [Tiny-Lane/xbox-voxel-demo-runner](https://github.com/Tiny-Lane/xbox-voxel-demo-runner)；清理重复的 `compare.py` 与 `runner/`，拆出 `workload.h`，并新增纯 UMA 纹理模式（`uma-tex-linear` / `uma-tex-tiled`）、结构化 `result.json` 输出与前台 `-Present`（`PresentX` + UMA color RT）支持。

在 BoxPCXS 合并 `4ceb4df`（`DEMO-PERF-01` 普通 SRV 负缓存 + XMem 私有 64 KiB WriteWatch）、`292ce6e`（Compute Dispatch UAV 屏障合并）、`bfe553b`（`DEMO-DEVICE-01`）、`11be663`（`DEMO-CLEAR-01`）、`1457ecb`（`DEMO-LIST-01`）以及 Lazy 描述符状态/表扫描 `ListRefreshMemo` 收尾后，最新复测结果如下：

| 场景 | 帧数 / Dispatch | 结果 | 关键指标 |
|---|---:|---|---|
| `-Mode standard -ApiProbe default-device` | 60 / 4 | PASS (exit=0) | 默认设备 `HRESULT=0`，冷/热读回零错误 |
| `-Mode standard -ApiProbe standard-list` | 60 / 4 | PASS (exit=0) | 零 flags CommandList Reset/提交/读回零错误 |
| `-Mode standard -ApiProbe committed-rt` | 60 / 4 | PASS (exit=0) | Committed RTV/DSV Clear/Draw/Copy/读回零错误 |
| `-Mode uma-tex-tiled -Present` | 60 / 4 | PASS (exit=0) | `presents=60`，`uma_color_rt=1`，`pattern_bad=0`，`non_sky=147091`，warm median `0.919 ms`，图像哈希 `4b24bb11530c879e` |
| `-Mode standard` | 60 / 4 | PASS (exit=0) | `pattern_bad=0`，`non_sky=147091`，warm median `0.798 ms`，与 `uma-tex-tiled -Present` 像素哈希完全一致（`4b24bb11530c879e`） |
| `-Profile Performance -Mode standard` | 2200 / 32 | PASS (exit=0) | `tblUma` 从早期 `472.13 ms` 降至 `7.41 ms`，`tableOpt.memo=67549/67551`，`refresh calls=0` |
| `-Profile Performance -Mode uma-tiled` | 2200 / 32 | PASS (exit=0) | `tblUma=116.58 ms`，动态 WriteWatch 增量同步 `defSync=2047 (8.02 MB)`，冷/热读回零错误 |

## 下一阶段测试建议（非已确认缺陷）

保持同源、可切换工作负载：先为现有每帧录制路径增加分段 CPU 时间、首帧懒 PSO 等待与 descriptor 绑定阶段计时；再加入 chunk 多 draw、大型动态描述符池、流式资源、跨队列 compute、subresource/alias、HDR、多 RT、真实图形呈现。每种增量需先确保 Windows 与 guest 的读回及视觉输出一致，再比较开销。早期 4 descriptor / 1 indirect draw 每帧不足以覆盖大型 3D 标题的内存压力或复杂光照路径（后续已扩展至 `indirect-batch`、`hdr-alias`、`descriptor-churn` 与 `heavy-stress` 工作负载）。

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <d3d12.h>
#include <dxgi1_6.h>
#include <wrl/client.h>

#include "scarlett_translated_shader_cache.h"
#include "translated/graphics_warm_record.h"
#include "translated/translated_pipeline_library.h"
#include "translated/translated_root_signature_cache.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <filesystem>
#include <fstream>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

using Microsoft::WRL::ComPtr;
using Clock = std::chrono::steady_clock;
namespace tsc = pc_compat::translated_shader_cache;
namespace gwarm = pc_compat::translated_gfx::warm;

constexpr unsigned kDefaultJobs = 12u;
constexpr unsigned kMaxJobs = 64u;
constexpr uint32_t kLargeRecordBytes = 128u * 1024u;
// Bit 3 of tsc::PackHeader::targetFlags (PCSHPK01 v1 knownFlags=0xFF0F in
// boxpcxs/d3d12_xs/scarlett_translated_shader_cache.h).
constexpr uint32_t kTargetFlagBvhEmptyBranch = 1u << 3u;

using tsc::PipelineCacheHeader;
struct FileHandle {
    HANDLE value = INVALID_HANDLE_VALUE;
    ~FileHandle()
    {
        if (value != INVALID_HANDLE_VALUE && value != nullptr) {
            CloseHandle(value);
        }
    }
    FileHandle() = default;
    FileHandle(const FileHandle&) = delete;
    FileHandle& operator=(const FileHandle&) = delete;
};

bool FileExistsRegular(const std::filesystem::path& p) noexcept
{
    const DWORD attr = GetFileAttributesW(p.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY) == 0u;
}

bool ReadEnvWString(const wchar_t* name, std::wstring& outValue)
{
    outValue.clear();
    if (!name || !*name) {
        return false;
    }
    wchar_t buf[32768]{};
    const DWORD len = GetEnvironmentVariableW(name, buf, static_cast<DWORD>(std::size(buf)));
    if (len == 0u || len >= std::size(buf)) {
        return false;
    }
    outValue.assign(buf, len);
    return true;
}

bool IsLowerHexSha256(std::string_view text) noexcept
{
    return text.size() == 64u && std::all_of(text.begin(), text.end(), [](char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
    });
}

std::unordered_set<std::string> LoadWarmComputeHistory(const std::filesystem::path& historyPath)
{
    std::unordered_set<std::string> known;
    std::ifstream history(historyPath);
    for (std::string line; std::getline(history, line);) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (IsLowerHexSha256(line)) {
            known.insert(std::move(line));
        }
    }
    return known;
}

std::filesystem::path GetExecutableDir()
{
    wchar_t buf[MAX_PATH]{};
    const DWORD len = GetModuleFileNameW(nullptr, buf, MAX_PATH);
    if (len == 0u || len >= MAX_PATH) {
        return std::filesystem::current_path();
    }
    return std::filesystem::path(std::wstring(buf, len)).parent_path();
}

bool IsBoxPcXsRoot(const std::filesystem::path& root)
{
    return FileExistsRegular(root / L"d3d12_xs" / L"scarlett_translated_shader_cache.h");
}

std::filesystem::path FindBoxPcXsRoot()
{
    std::wstring configuredRoot;
    if (ReadEnvWString(L"BOXPCXS_ROOT", configuredRoot)) {
        const std::filesystem::path configured(configuredRoot);
        return IsBoxPcXsRoot(configured) ? configured : std::filesystem::path{};
    }

    std::array<std::filesystem::path, 2> roots{
        GetExecutableDir(),
        std::filesystem::current_path()
    };
    for (const auto& start : roots) {
        std::error_code ec;
        std::filesystem::path cur = std::filesystem::weakly_canonical(start, ec);
        if (ec) {
            cur = start;
        }
        for (int depth = 0; depth < 12 && !cur.empty(); ++depth) {
            if (IsBoxPcXsRoot(cur)) {
                return cur;
            }
            const auto sibling = cur / L"boxpcxs";
            if (IsBoxPcXsRoot(sibling)) {
                return sibling;
            }
            const auto parent = cur.parent_path();
            const auto parentSibling = parent / L"boxpcxs";
            if (IsBoxPcXsRoot(parentSibling)) {
                return parentSibling;
            }
            if (parent == cur) {
                break;
            }
            cur = parent;
        }
    }
    return {};
}

std::filesystem::path AutoDetectPackPath(const std::filesystem::path& boxPcXsRoot)
{
    // Reuse boxpcxs pack resolution first (PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK,
    // PC_COMPAT_D3D12_SHADER_CACHE_DIR, and module-relative lookup).
    const std::wstring sharedDefault = tsc::detail::ResolveDefaultPackPath();
    if (!sharedDefault.empty()) {
        return std::filesystem::path(sharedDefault);
    }

    // Fail closed if the caller explicitly set a pack/cache env override that did not resolve.
    std::wstring envOverride;
    if (ReadEnvWString(L"PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK", envOverride) ||
        ReadEnvWString(L"PC_COMPAT_D3D12_SHADER_CACHE_DIR", envOverride)) {
        return {};
    }

    if (!boxPcXsRoot.empty()) {
        const auto packDir = boxPcXsRoot / L"bin";
        std::error_code ec;
        std::filesystem::path detected;
        for (std::filesystem::directory_iterator it(packDir, ec), end; !ec && it != end; it.increment(ec)) {
            if (!it->is_regular_file(ec) || it->path().extension() != L".pcshp") {
                continue;
            }
            if (!detected.empty()) {
                return {};
            }
            detected = it->path();
        }
        if (!ec && !detected.empty()) {
            return detected;
        }
    }
    return {};
}

std::string WideToUtf8(std::wstring_view w)
{
    if (w.empty()) {
        return {};
    }
    const int needed = WideCharToMultiByte(
        CP_UTF8, 0u, w.data(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) {
        return {};
    }
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(
        CP_UTF8, 0u, w.data(), static_cast<int>(w.size()), out.data(), needed, nullptr, nullptr);
    return out;
}

struct CliOptions {
    std::filesystem::path packPath;
    std::filesystem::path outDir;
    unsigned jobs = kDefaultJobs;
    int adapterIndex = -1;
    size_t limit = 0u;
    size_t startIndex = 0u;
    uint32_t maxRecordBytes = 0u;
    bool useWarp = false;
    bool forceRebuild = false;
    bool forceSave = false;
    bool includeStaticSamplers = false;
    bool warmDriverCache = false;
    bool knownComputeOnly = false;
    bool staticOnly = false;
    bool listTargets = false;
    bool driverWorker = false;
    std::unordered_set<std::string> selectedHashes;
    bool inspectOnly = false;
    bool quiet = false;
    bool showHelp = false;
};

void PrintUsage()
{
    std::printf(
        "Usage: precompile_shaders.exe [options]\n"
        "  --pack <path>              Path to translated shader pack (.pcshp)\n"
        "  --out-dir <dir>            Output directory for pipeline_library_<adapter>.psolib\n"
        "  --jobs <N>                 Worker thread count (default: %u, range: 1..%u)\n"
        "  --adapter <index>          DXGI hardware adapter index (default: high-performance GPU)\n"
        "  --warp                     Use Microsoft Basic Render Driver (WARP)\n"
        "  --start-index <N>          Skip N targets after deterministic sort (zero-based)\n"
        "  --limit <N>                Process at most N remaining compute targets\n"
        "  --max-record-bytes <N>     Skip compute records larger than N bytes\n"
        "  --force                    Rebuild .psolib from scratch (ignore existing entries)\n"
        "  --force-save               Always rewrite .psolib even when cached == total\n"
        "  --include-static-samplers  Store static-sampler compute PSOs in .psolib with\n"
        "                             deterministic '_ss' keys after deterministic sampler\n"
        "                             priming (all verified adapters unless disabled via env)\n"
        "  --warm-driver-cache        Compile static-sampler compute PSOs to warm the GPU driver\n"
        "                             cache without storing '_ss' entries into .psolib (safe on\n"
        "                             all adapters)\n"
        "  --known-compute            Only compile observed Compute PSOs from warm_compute_psos.txt\n"
        "  --static-only              Select only Compute PSOs with static samplers\n"
        "  --list-targets             List selected source identities without compiling\n"
        "  --driver-worker            Isolated driver-cache worker; never publishes a .psolib\n"
        "  --target-sha <sha256>       Restrict to this identity (repeatable)\n"
        "  --inspect                  Read-only audit of pack, existing .psolib, and warm_graphics_v1\n"
        "  --quiet                    Only print final summary and errors\n"
        "  --help                     Show this help message\n",
        kDefaultJobs, kMaxJobs);
}

bool ParseArgs(int argc, wchar_t** argv, CliOptions& opts)
{
    for (int i = 1; i < argc; ++i) {
        const std::wstring_view arg(argv[i]);
        if (arg == L"--help" || arg == L"-h" || arg == L"/?") {
            opts.showHelp = true;
            return true;
        }
        if (arg == L"--force") {
            opts.forceRebuild = true;
        } else if (arg == L"--force-save") {
            opts.forceSave = true;
        } else if (arg == L"--include-static-samplers") {
            opts.includeStaticSamplers = true;
        } else if (arg == L"--warm-driver-cache") {
            opts.warmDriverCache = true;
        } else if (arg == L"--known-compute") {
            opts.knownComputeOnly = true;
        } else if (arg == L"--static-only") {
            opts.staticOnly = true;
        } else if (arg == L"--list-targets") {
            opts.listTargets = true;
        } else if (arg == L"--driver-worker") {
            opts.driverWorker = true;
            opts.warmDriverCache = true;
        } else if (arg == L"--target-sha" && i + 1 < argc) {
            auto sha = WideToUtf8(argv[++i]);
            if (!IsLowerHexSha256(sha)) {
                return false;
            }
            opts.selectedHashes.insert(std::move(sha));
        } else if (arg == L"--inspect") {
            opts.inspectOnly = true;
        } else if (arg == L"--warp") {
            opts.useWarp = true;
        } else if (arg == L"--quiet" || arg == L"-q") {
            opts.quiet = true;
        } else if (arg == L"--pack" && i + 1 < argc) {
            opts.packPath = argv[++i];
        } else if (arg == L"--out-dir" && i + 1 < argc) {
            opts.outDir = argv[++i];
        } else if (arg == L"--start-index" && i + 1 < argc) {
            wchar_t* end = nullptr;
            const wchar_t* value = argv[++i];
            const unsigned long long val = std::wcstoull(value, &end, 10);
            if (*value == L'-' || end == value || *end != L'\0' ||
                val > static_cast<unsigned long long>(SIZE_MAX)) {
                std::fprintf(stderr, "Invalid --start-index value.\n");
                return false;
            }
            opts.startIndex = static_cast<size_t>(val);
        } else if (arg == L"--limit" && i + 1 < argc) {
            wchar_t* end = nullptr;
            const unsigned long long val = std::wcstoull(argv[++i], &end, 10);
            if (end == argv[i] || *end != L'\0' || val == 0ull) {
                std::fprintf(stderr, "Invalid --limit value.\n");
                return false;
            }
            opts.limit = static_cast<size_t>(val);
        } else if (arg == L"--max-record-bytes" && i + 1 < argc) {
            wchar_t* end = nullptr;
            const unsigned long val = std::wcstoul(argv[++i], &end, 10);
            if (end == argv[i] || *end != L'\0' || val == 0ul) {
                std::fprintf(stderr, "Invalid --max-record-bytes value.\n");
                return false;
            }
            opts.maxRecordBytes = static_cast<uint32_t>(val);
        } else if ((arg == L"--jobs" || arg == L"-j") && i + 1 < argc) {
            wchar_t* end = nullptr;
            const unsigned long val = std::wcstoul(argv[++i], &end, 10);
            if (end == argv[i] || *end != L'\0' || val == 0ul) {
                std::fprintf(stderr, "Invalid --jobs value.\n");
                return false;
            }
            opts.jobs = static_cast<unsigned>(std::min<unsigned long>(val, kMaxJobs));
        } else if (arg == L"--adapter" && i + 1 < argc) {
            wchar_t* end = nullptr;
            const long val = std::wcstol(argv[++i], &end, 10);
            if (end == argv[i] || *end != L'\0' || val < 0l) {
                std::fprintf(stderr, "Invalid --adapter index.\n");
                return false;
            }
            opts.adapterIndex = static_cast<int>(val);
        } else {
            std::fprintf(stderr, "Unknown or incomplete argument: %s\n", WideToUtf8(arg).c_str());
            return false;
        }
    }
    if (opts.driverWorker && (opts.forceRebuild || opts.forceSave || opts.includeStaticSamplers || opts.inspectOnly)) {
        std::fprintf(stderr, "Driver workers cannot modify the shared pipeline library.\n");
        return false;
    }
    if (opts.forceRebuild && (opts.startIndex != 0u || opts.limit != 0u)) {
        std::fprintf(stderr, "--force cannot be combined with a partial target window; preserve the existing library when resuming.\n");
        return false;
    }
    return true;
}

using PfnCreateDxgiFactory1 = HRESULT(WINAPI*)(REFIID, void**);
using PfnD3D12CreateDevice = HRESULT(WINAPI*)(IUnknown*, D3D_FEATURE_LEVEL, REFIID, void**);

bool LoadSystemGraphicsEntryPoints(
    PfnCreateDxgiFactory1& outCreateFactory,
    PfnD3D12CreateDevice& outCreateDevice) noexcept
{
    const HMODULE dxgiMod = LoadLibraryExW(L"dxgi.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    const HMODULE d3d12Mod = LoadLibraryExW(L"d3d12.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!dxgiMod || !d3d12Mod) {
        return false;
    }
    outCreateFactory = reinterpret_cast<PfnCreateDxgiFactory1>(
        GetProcAddress(dxgiMod, "CreateDXGIFactory1"));
    outCreateDevice = reinterpret_cast<PfnD3D12CreateDevice>(
        GetProcAddress(d3d12Mod, "D3D12CreateDevice"));
    return outCreateFactory != nullptr && outCreateDevice != nullptr;
}

HRESULT CreateTargetDevice(
    const CliOptions& opts,
    ComPtr<ID3D12Device1>& outDevice1,
    DXGI_ADAPTER_DESC1& outAdapterDesc)
{
    PfnCreateDxgiFactory1 fnCreateFactory = nullptr;
    PfnD3D12CreateDevice fnCreateDevice = nullptr;
    if (!LoadSystemGraphicsEntryPoints(fnCreateFactory, fnCreateDevice)) {
        return E_FAIL;
    }

    ComPtr<IDXGIFactory1> factory1;
    HRESULT hr = fnCreateFactory(IID_PPV_ARGS(factory1.GetAddressOf()));
    if (FAILED(hr) || !factory1) {
        return FAILED(hr) ? hr : E_FAIL;
    }

    ComPtr<IDXGIAdapter1> chosen;
    if (opts.useWarp) {
        ComPtr<IDXGIFactory4> factory4;
        if (SUCCEEDED(factory1.As(&factory4))) {
            hr = factory4->EnumWarpAdapter(IID_PPV_ARGS(chosen.GetAddressOf()));
            if (FAILED(hr)) {
                return hr;
            }
        }
    } else if (opts.adapterIndex >= 0) {
        hr = factory1->EnumAdapters1(static_cast<UINT>(opts.adapterIndex), chosen.GetAddressOf());
        if (FAILED(hr)) {
            return hr;
        }
    } else {
        ComPtr<IDXGIFactory6> factory6;
        if (SUCCEEDED(factory1.As(&factory6))) {
            for (UINT i = 0u;; ++i) {
                ComPtr<IDXGIAdapter1> cand;
                if (FAILED(factory6->EnumAdapterByGpuPreference(
                        i, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, IID_PPV_ARGS(cand.GetAddressOf())))) {
                    break;
                }
                DXGI_ADAPTER_DESC1 desc{};
                if (SUCCEEDED(cand->GetDesc1(&desc)) &&
                    (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) == 0u) {
                    chosen = std::move(cand);
                    break;
                }
            }
        }
        if (!chosen) {
            for (UINT i = 0u;; ++i) {
                ComPtr<IDXGIAdapter1> cand;
                if (FAILED(factory1->EnumAdapters1(i, cand.GetAddressOf()))) {
                    break;
                }
                DXGI_ADAPTER_DESC1 desc{};
                if (SUCCEEDED(cand->GetDesc1(&desc)) &&
                    (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) == 0u) {
                    chosen = std::move(cand);
                    break;
                }
            }
        }
    }

    if (!chosen) {
        return DXGI_ERROR_NOT_FOUND;
    }
    hr = chosen->GetDesc1(&outAdapterDesc);
    if (FAILED(hr)) {
        return hr;
    }
    ComPtr<ID3D12Device> device;
    hr = fnCreateDevice(chosen.Get(), D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(device.GetAddressOf()));
    if (FAILED(hr) || !device) {
        return FAILED(hr) ? hr : E_FAIL;
    }
    return device.As(&outDevice1);
}

struct WarmGraphicsAudit {
    bool dirPresent = false;
    size_t totalRecords = 0u;
    size_t validRecords = 0u;
    size_t invalidRecords = 0u;
    size_t vsRecords = 0u;
    size_t meshRecords = 0u;
    size_t staticSamplerRecords = 0u;
    size_t nonStaticSamplerRecords = 0u;
    size_t missingFromPack = 0u;
};

// Audits captured native graphics PSO state records under warm_graphics_v1/*.gpr
// using boxpcxs's shared graphics_warm_record.h decoder and PackCache index.
WarmGraphicsAudit InspectWarmGraphicsRecords(
    const tsc::PackCache& pack, const std::filesystem::path& warmGfxDir)
{
    WarmGraphicsAudit audit{};
    std::error_code ec;
    if (!std::filesystem::is_directory(warmGfxDir, ec)) {
        return audit;
    }
    audit.dirPresent = true;

    std::vector<uint8_t> raw;
    raw.reserve(gwarm::kMaxRecordBytes);
    for (const auto& item : std::filesystem::directory_iterator(warmGfxDir, ec)) {
        if (ec) {
            break;
        }
        if (!item.is_regular_file(ec) || ec) {
            continue;
        }
        const auto& path = item.path();
        if (_wcsicmp(path.extension().c_str(), L".gpr") != 0) {
            continue;
        }
        ++audit.totalRecords;

        FileHandle file;
        file.value = CreateFileW(
            path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
            nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        LARGE_INTEGER len{};
        if (file.value == INVALID_HANDLE_VALUE || !GetFileSizeEx(file.value, &len) ||
            len.QuadPart <= 0 || static_cast<size_t>(len.QuadPart) > gwarm::kMaxRecordBytes) {
            ++audit.invalidRecords;
            continue;
        }
        raw.resize(static_cast<size_t>(len.QuadPart));
        DWORD got = 0u;
        if (!ReadFile(file.value, raw.data(), static_cast<DWORD>(raw.size()), &got, nullptr) ||
            got != raw.size()) {
            ++audit.invalidRecords;
            continue;
        }

        gwarm::Record rec{};
        if (!gwarm::Decode(raw, rec)) {
            ++audit.invalidRecords;
            continue;
        }
        ++audit.validRecords;
        if (rec.mesh) {
            ++audit.meshRecords;
        } else {
            ++audit.vsRecords;
        }
        const tsc::PackIndexEntry* primEntry = pack.FindIndexEntry(
            rec.mesh ? tsc::Stage::Mesh : tsc::Stage::Vertex, rec.primary);
        const tsc::PackIndexEntry* psEntry =
            rec.hasPixel ? pack.FindIndexEntry(tsc::Stage::Pixel, rec.pixel) : nullptr;
        if (!primEntry || (rec.hasPixel && !psEntry)) {
            ++audit.missingFromPack;
            continue;
        }
        const uint32_t combined = primEntry->featureMask | (psEntry ? psEntry->featureMask : 0u);
        if ((combined & tsc::kFeatStaticSamplers) != 0u) {
            ++audit.staticSamplerRecords;
        } else {
            ++audit.nonStaticSamplerRecords;
        }
    }
    return audit;
}

} // namespace

int wmain(int argc, wchar_t** argv)
{
    const auto processStart = Clock::now();
    const auto msSince = [](Clock::time_point start) {
        return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
    };
    CliOptions opts{};
    if (!ParseArgs(argc, argv, opts)) {
        PrintUsage();
        return 2;
    }
    if (opts.showHelp) {
        PrintUsage();
        return 0;
    }

    const std::filesystem::path boxPcXsRoot = FindBoxPcXsRoot();
    if (opts.packPath.empty()) {
        opts.packPath = AutoDetectPackPath(boxPcXsRoot);
    }
    if (opts.packPath.empty() || !FileExistsRegular(opts.packPath)) {
        std::fprintf(stderr, "Error: translated shader pack (.pcshp) not found.\n");
        return 1;
    }

    if (opts.outDir.empty()) {
        std::wstring envDir;
        if (ReadEnvWString(L"PC_COMPAT_D3D12_PSO_CACHE_DIR", envDir)) {
            opts.outDir = std::filesystem::path(std::move(envDir));
        } else {
            opts.outDir = opts.packPath.parent_path();
        }
    }

    tsc::PackCache pack;
    if (!pack.Open(opts.packPath.c_str()) || !pack.IsLoaded()) {
        std::fprintf(stderr, "Error: failed to open shader pack: %s\n",
                     WideToUtf8(opts.packPath.wstring()).c_str());
        return 1;
    }
    const tsc::PackHeader& packHdr = pack.Header();
    if (packHdr.version != tsc::kFormatVersion || !packHdr.HasKnownTarget()) {
        std::fprintf(stderr, "Error: unsupported shader pack ABI (version=%u targetFlags=0x%X).\n",
                     packHdr.version, packHdr.targetFlags);
        return 1;
    }

    ComPtr<ID3D12Device1> device1;
    DXGI_ADAPTER_DESC1 adapterDesc{};
    const auto deviceStart = Clock::now();
    const HRESULT devHr = CreateTargetDevice(opts, device1, adapterDesc);
    const double deviceMs = msSince(deviceStart);
    if (FAILED(devHr) || !device1) {
        std::fprintf(stderr, "Error: failed to create D3D12 device (hr=0x%08lX).\n",
                     static_cast<unsigned long>(devHr));
        return 1;
    }
    tsc::ScopedDeviceTranslationCacheCleanup deviceCacheCleanup(device1.Get());

    // Use the very same deterministic sampler ordering as the game runtime.
    std::vector<ComPtr<ID3D12RootSignature>> primedSamplerRoots;
    const auto primeStart = Clock::now();
    if (!opts.listTargets && (opts.warmDriverCache || opts.includeStaticSamplers)) {
        const HRESULT primeHr = pack.PrimeStaticSamplers(device1.Get(), primedSamplerRoots);
        if (FAILED(primeHr)) {
            std::fprintf(stderr, "Static sampler priming failed (hr=0x%08lX).\n", static_cast<unsigned long>(primeHr));
            return 1;
        }
        std::printf("Primed %zu unique static sampler states.\n", primedSamplerRoots.size());
    }
    const double primeMs = msSince(primeStart);
    // Derive filename and PCPL v5 header identity from reboot-stable PCI
    // hardware IDs + UMD driver version instead of volatile per-boot DXGI LUID.
    const LUID luid = device1->GetAdapterLuid();
    auto cacheAdapter = tsc::QueryStablePipelineAdapterIdentity(luid);
    if (!cacheAdapter.hasHardwareIds) {
        cacheAdapter.vendorId = adapterDesc.VendorId;
        cacheAdapter.deviceId = adapterDesc.DeviceId;
        cacheAdapter.subSysId = adapterDesc.SubSysId;
        cacheAdapter.revision = adapterDesc.Revision;
        cacheAdapter.hasHardwareIds = true;
    }
    const uint64_t driverVersion = cacheAdapter.driverVersion;
    const PipelineCacheHeader expectedHeader =
        tsc::MakeStablePipelineCacheHeader(cacheAdapter, driverVersion, 0u);
    const uint64_t stableAdapterHash = tsc::ExtractStableAdapterHash(expectedHeader);
    if (!opts.quiet) {
        std::printf("Driver cache identity: %016llx (stable adapter %016llx)\n",
                    static_cast<unsigned long long>(driverVersion),
                    static_cast<unsigned long long>(stableAdapterHash));
    }

    // Unified persistent pipeline library (shared directly with d3d12_xs runtime;
    // operates standalone with zero dependency on boxpcxs-host.exe).
    // Open before policy/history checks so TranslatedPipelineLibrary provides the
    // single source of truth for path, static-sampler disk-cache policy, and warm history.
    std::unique_ptr<tsc::TranslatedPipelineLibrary> library;
    bool loadedExistingLib = false;
    std::filesystem::path targetPath;
    if (!opts.driverWorker && !opts.listTargets) {
        library = std::make_unique<tsc::TranslatedPipelineLibrary>(
            device1.Get(), opts.outDir, driverVersion, /*flags=*/0u,
            /*openExisting=*/!opts.forceRebuild);
        if (FAILED(library->Status())) {
            std::fprintf(stderr, "Error: CreatePipelineLibrary failed (hr=0x%08lX).\n",
                         static_cast<unsigned long>(library->Status()));
            return 1;
        }
        loadedExistingLib = library->IsWarmLibrary();
        targetPath = library->Path();
    }

    // PackCache::PrimeStaticSamplers() establishes deterministic static sampler
    // table ordering before PSO creation/load, matching translated_pipeline_library.cpp.
    const bool staticSamplerPsolibSafe =
        library ? library->StaticSamplerDiskCacheAllowed() : (adapterDesc.VendorId != 0u);
    if (opts.includeStaticSamplers && !staticSamplerPsolibSafe) {
        std::fprintf(
            stderr,
            "Error: --include-static-samplers refused on adapter '%s' (VendorId=0x%04X):\n"
            "       static-sampler .psolib disk caching is disabled or adapter vendor ID is unknown.\n",
            WideToUtf8(adapterDesc.Description).c_str(),
            static_cast<unsigned>(adapterDesc.VendorId));
        return 2;
    }
    const bool storeStaticSamplersInPsolib =
        opts.includeStaticSamplers && staticSamplerPsolibSafe;
    const bool processStaticSamplers =
        storeStaticSamplersInPsolib || opts.warmDriverCache;

    if (targetPath.empty()) {
        const std::wstring libFileName = tsc::FormatStablePipelineLibraryFileName(stableAdapterHash);
        std::error_code ec;
        targetPath = std::filesystem::absolute(opts.outDir / libFileName, ec);
        if (ec) {
            std::fprintf(stderr, "Error: invalid output directory.\n");
            return 1;
        }
    }

    // Match boxpcxs runtime compute feature-mask policy (device_pso_creation.cpp /
    // device_fast_state.cpp) using the shared env gates from scarlett_translated_shader_cache.h.
    uint32_t runtimeRejectMask = tsc::kRejectFeatureMaskWithStrides & ~tsc::kFeatHalfViews;
    if (tsc::SlotMemoryOptInEnabledByEnv() || tsc::BvhRaytracingEnabledByEnv()) {
        runtimeRejectMask &= ~tsc::kFeatSlotMemory;
    }
    if (tsc::RootIndexedViewsOptInEnabledByEnv()) {
        runtimeRejectMask &= ~tsc::kFeatRootIndexedViews;
    }
    const uint32_t precompileRejectMask = processStaticSamplers
        ? runtimeRejectMask : (runtimeRejectMask | tsc::kFeatStaticSamplers);
    std::unordered_set<std::string> knownCompute;
    if (opts.knownComputeOnly) {
        if (library) {
            const auto warmShas = library->SnapshotWarmComputeShas();
            knownCompute.reserve(warmShas.size());
            for (const auto& sha : warmShas) {
                knownCompute.insert(gwarm::Hex(sha));
            }
        } else {
            knownCompute = LoadWarmComputeHistory(opts.outDir / L"warm_compute_psos.txt");
        }
        if (knownCompute.empty()) {
            std::fprintf(stderr, "No valid observed Compute identities found in warm_compute_psos.txt.\n");
            return 1;
        }
        std::printf("Known Compute history: %zu identities.\n", knownCompute.size());
    }
    std::vector<const tsc::PackIndexEntry*> targets;
    targets.reserve(2048u);
    size_t totalComputeInPack = 0u;
    size_t targetSlotMemory = 0u;
    size_t targetBvhEmpty = 0u;
    size_t targetStaticSamplers = 0u;
    size_t targetLarge = 0u;
    size_t skippedStaticSamplers = 0u;
    size_t skippedFeatureMask = 0u;
    size_t skippedLargeCap = 0u;
    for (size_t i = 0u; i < pack.EntryCount(); ++i) {
        const tsc::PackIndexEntry& entry = pack.EntryAt(i);
        if (entry.stage != static_cast<uint32_t>(tsc::Stage::Compute)) {
            continue;
        }
        ++totalComputeInPack;
        if (opts.knownComputeOnly || !opts.selectedHashes.empty()) {
            const std::string hex = gwarm::Hex(entry.sourceSha256);
            if (opts.knownComputeOnly && !knownCompute.contains(hex)) continue;
            if (!opts.selectedHashes.empty() && !opts.selectedHashes.contains(hex)) continue;
        }
        if (opts.staticOnly && (entry.featureMask & tsc::kFeatStaticSamplers) == 0u) continue;
        if (!processStaticSamplers && (entry.featureMask & tsc::kFeatStaticSamplers) != 0u) {
            ++skippedStaticSamplers;
            continue;
        }
        if ((entry.featureMask & precompileRejectMask) != 0u) {
            ++skippedFeatureMask;
            continue;
        }
        if (opts.maxRecordBytes > 0u && entry.recordSize > opts.maxRecordBytes) {
            ++skippedLargeCap;
            continue;
        }
        targets.push_back(&entry);
    }
    // Stable size/identity ordering supports resumable target windows.
    // Sampler-table order is established separately, before worker threads start.
    std::sort(targets.begin(), targets.end(),
        [](const tsc::PackIndexEntry* lhs, const tsc::PackIndexEntry* rhs) noexcept {
            if (lhs->recordSize != rhs->recordSize) {
                return lhs->recordSize < rhs->recordSize;
            }
            return lhs->sourceSha256 < rhs->sourceSha256;
        });
    const size_t allTargets = targets.size();
    if (opts.startIndex >= allTargets && opts.startIndex != 0u) {
        std::fprintf(stderr, "Start index %zu is outside %zu targets.\n", opts.startIndex, allTargets);
        return 1;
    }
    targets.erase(targets.begin(), targets.begin() + static_cast<std::ptrdiff_t>(opts.startIndex));
    if (opts.limit > 0u && targets.size() > opts.limit) {
        targets.resize(opts.limit);
    }
    if (!opts.quiet) {
        std::printf("Target window: [%zu,%zu) of %zu; reuse identical pack and filters when resuming.\n",
                    opts.startIndex, opts.startIndex + targets.size(), allTargets);
    }
    if (opts.listTargets) {
        for (const auto* entry : targets) {
            std::printf("TARGET %s %u\n", gwarm::Hex(entry->sourceSha256).c_str(), entry->recordSize);
        }
        return targets.empty() ? 1 : 0;
    }
    for (const tsc::PackIndexEntry* entry : targets) {
        if ((entry->featureMask & tsc::kFeatSlotMemory) != 0u) {
            ++targetSlotMemory;
        }
        if ((entry->featureMask & tsc::kFeatBvhEmptyBranch) != 0u) {
            ++targetBvhEmpty;
        }
        if ((entry->featureMask & tsc::kFeatStaticSamplers) != 0u) {
            ++targetStaticSamplers;
        }
        if (entry->recordSize > kLargeRecordBytes) {
            ++targetLarge;
        }
    }

    if (!opts.quiet) {
        const bool packHasBvhEmpty =
            (packHdr.targetFlags & kTargetFlagBvhEmptyBranch) != 0u;
        std::printf(
            "Adapter: %s (VendorId=0x%04X, DeviceId=0x%04X, StableId=%016llx, LUID %08x%08x, static_sampler_psolib=%s)\n"
            "Pack:    %s (ver=%u, maxWave=%u, rdna=%u, validated=%u, halfViews=%u, viewLimit=%u, rawBase=%u, "
            "compute=%zu, target=%zu [slot_mem=%zu, bvh_empty=%zu, static_sampler=%zu, large=%zu], "
            "skipped_static_sampler=%zu, skipped_feat=%zu, skipped_size=%zu, bvh_empty_branch=%s)\n"
            "Output:  %s (%s PCPL v%u, shards=%u)\n"
            "Mode:    %s (jobs=%u)\n",
            WideToUtf8(adapterDesc.Description).c_str(),
            static_cast<unsigned>(adapterDesc.VendorId),
            static_cast<unsigned>(adapterDesc.DeviceId),
            static_cast<unsigned long long>(stableAdapterHash),
            static_cast<unsigned>(luid.HighPart),
            static_cast<unsigned>(luid.LowPart),
            staticSamplerPsolibSafe ? "allowed" : "disabled",
            WideToUtf8(opts.packPath.wstring()).c_str(),
            packHdr.version,
            packHdr.MaxWave(),
            packHdr.IsRdna() ? 1u : 0u,
            packHdr.IsValidated() ? 1u : 0u,
            packHdr.HasHalfViews() ? 1u : 0u,
            packHdr.viewHeapLimit,
            packHdr.rawViewsBase,
            totalComputeInPack,
            targets.size(),
            targetSlotMemory,
            targetBvhEmpty,
            targetStaticSamplers,
            targetLarge,
            skippedStaticSamplers,
            skippedFeatureMask,
            skippedLargeCap,
            packHasBvhEmpty ? "on" : "off",
            WideToUtf8(targetPath.wstring()).c_str(),
            loadedExistingLib ? "loaded existing" : "fresh",
            tsc::kStablePipelineCacheVersion,
            library ? library->LibraryShardCount() : 0u,
            opts.inspectOnly ? "inspect-only" : "precompile",
            opts.jobs);
        if (storeStaticSamplersInPsolib && !opts.inspectOnly) {
            std::printf(
                "Note:    --include-static-samplers active with deterministic sampler priming "
                "('_ss' keys stored in .psolib)\n");
        }
        if (opts.warmDriverCache && !storeStaticSamplersInPsolib && !opts.inspectOnly) {
            std::printf(
                "Note:    --warm-driver-cache active (static-sampler PSOs compiled for driver "
                "cache only; 0 '_ss' entries stored in .psolib)\n");
        }
        std::fflush(stdout);
    }

    const auto startTime = Clock::now();
    const double setupMs = msSince(processStart);
    std::atomic<size_t> nextIndex{0u};
    std::atomic<size_t> completed{0u};
    std::atomic<size_t> compiled{0u};
    std::atomic<size_t> driverWarmed{0u};
    std::atomic<size_t> cached{0u};
    std::atomic<size_t> missing{0u};
    std::atomic<size_t> failed{0u};
    std::atomic<size_t> skippedDynamic{0u};

    std::mutex logMutex;

    const unsigned workerCount = std::max(1u, std::min<unsigned>(
        opts.jobs, static_cast<unsigned>(std::max<size_t>(1u, targets.size()))));

    auto elapsedSec = [&startTime]() -> double {
        return std::chrono::duration<double>(Clock::now() - startTime).count();
    };

    auto maybeReportProgress = [&](size_t done) {
        if (opts.quiet) {
            return;
        }
        const size_t total = targets.size();
        if (done == total || (done % 100u) == 0u) {
            const std::lock_guard<std::mutex> lock(logMutex);
            if (opts.inspectOnly) {
                std::printf("[%zu/%zu] cached=%zu missing=%zu failed=%zu elapsed=%.1fs\n",
                            done, total,
                            cached.load(std::memory_order_relaxed),
                            missing.load(std::memory_order_relaxed),
                            failed.load(std::memory_order_relaxed),
                            elapsedSec());
            } else {
                std::printf("[%zu/%zu] compiled=%zu driver_warmed=%zu cached=%zu failed=%zu elapsed=%.1fs\n",
                            done, total,
                            compiled.load(std::memory_order_relaxed),
                            driverWarmed.load(std::memory_order_relaxed),
                            cached.load(std::memory_order_relaxed),
                            failed.load(std::memory_order_relaxed),
                            elapsedSec());
            }
            std::fflush(stdout);
        }
    };

    auto workerFn = [&]() {
        for (;;) {
            const size_t idx = nextIndex.fetch_add(1u, std::memory_order_relaxed);
            if (idx >= targets.size()) {
                break;
            }
            const tsc::PackIndexEntry& entry = *targets[idx];

            const bool hasStaticSamplers = (entry.featureMask & tsc::kFeatStaticSamplers) != 0u;
            const bool driverWarmOnly = hasStaticSamplers && !storeStaticSamplersInPsolib;
            const auto targetStart = Clock::now();
            auto reportTarget = [&](const char* result) {
                if (!opts.driverWorker) return;
                const std::lock_guard lock(logMutex);
                const auto ms = std::chrono::duration<double, std::milli>(Clock::now() - targetStart).count();
                std::printf("RESULT %s %s %.3f\n", gwarm::Hex(entry.sourceSha256).c_str(), result, ms);
                std::fflush(stdout);
            };
            if (opts.driverWorker) {
                const std::lock_guard lock(logMutex);
                std::printf("BEGIN %s\n", gwarm::Hex(entry.sourceSha256).c_str());
                std::fflush(stdout);
            }
            if (hasStaticSamplers && !processStaticSamplers) {
                reportTarget("failed");
                skippedDynamic.fetch_add(1u, std::memory_order_relaxed);
                maybeReportProgress(completed.fetch_add(1u, std::memory_order_relaxed) + 1u);
                continue;
            }

            tsc::UnifiedComputeBuildOptions buildOpts{};
            buildOpts.inspectOnly = opts.inspectOnly;
            const bool buildDriverWarmOnly = driverWarmOnly || opts.driverWorker;
            buildOpts.allowStaticSamplerDiskCache = storeStaticSamplersInPsolib;
            buildOpts.recordSlowHistory = false;

            tsc::UnifiedComputeBuildResult buildRes{};
            const HRESULT buildHr = tsc::BuildComputePsoUnified(
                device1.Get(), pack, entry, library.get(), buildOpts, buildRes);
            if (buildRes.outcome == tsc::UnifiedComputeBuildOutcome::Cached) {
                reportTarget("cached");
                cached.fetch_add(1u, std::memory_order_relaxed);
            } else if (buildRes.outcome == tsc::UnifiedComputeBuildOutcome::MissingInspect) {
                missing.fetch_add(1u, std::memory_order_relaxed);
            } else if (FAILED(buildHr) || !buildRes.pipeline) {
                reportTarget("failed");
                const size_t failCount = failed.fetch_add(1u, std::memory_order_relaxed) + 1u;
                if (failCount <= 8u) {
                    const std::lock_guard<std::mutex> lock(logMutex);
                    std::fprintf(stderr, "Warn: BuildComputePsoUnified failed for %s (hr=0x%08lX)\n",
                                 gwarm::Hex(entry.sourceSha256).c_str(), static_cast<unsigned long>(buildHr));
                }
            } else if (buildDriverWarmOnly) {
                reportTarget("warmed");
                // Intentionally do not store into .psolib when driver-warming only.
                driverWarmed.fetch_add(1u, std::memory_order_relaxed);
            } else if (buildRes.outcome == tsc::UnifiedComputeBuildOutcome::CompiledStored) {
                compiled.fetch_add(1u, std::memory_order_relaxed);
            } else {
                // Already stored in library by a racing worker or pre-existing key.
                cached.fetch_add(1u, std::memory_order_relaxed);
            }

            maybeReportProgress(completed.fetch_add(1u, std::memory_order_relaxed) + 1u);
        }
    };

    if (!targets.empty()) {
        std::vector<std::thread> threads;
        threads.reserve(workerCount);
        for (unsigned t = 0u; t < workerCount; ++t) {
            threads.emplace_back(workerFn);
        }
        for (auto& th : threads) {
            th.join();
        }
    }

    const size_t totalCompiled = compiled.load(std::memory_order_relaxed);
    const size_t totalDriverWarmed = driverWarmed.load(std::memory_order_relaxed);
    const size_t totalCached = cached.load(std::memory_order_relaxed);
    const size_t totalMissing = missing.load(std::memory_order_relaxed);
    const size_t totalFailed = failed.load(std::memory_order_relaxed);
    const size_t totalSkipped = skippedDynamic.load(std::memory_order_relaxed);

    WarmGraphicsAudit warmGfx{};
    std::string warmGfxDirLabel;
    if (!opts.driverWorker) {
        if (const uint64_t packFp = pack.PackFingerprint(); packFp != 0ull) {
            wchar_t sub[32]{};
            std::swprintf(sub, std::size(sub), L"pack_%016llx", static_cast<unsigned long long>(packFp));
            const std::filesystem::path warmGfxDir =
                targetPath.parent_path() / L"warm_graphics_v1" / sub;
            warmGfxDirLabel = "warm_graphics_v1/" + WideToUtf8(sub);
            warmGfx = InspectWarmGraphicsRecords(pack, warmGfxDir);
        }
    }

    uint64_t savedBytes = 0ull;
    bool savedToDisk = false;
    if (library && !opts.driverWorker && !opts.inspectOnly &&
        (totalCompiled > 0u || !loadedExistingLib || opts.forceSave)) {
        const bool forceRewrite = (!loadedExistingLib || opts.forceSave);
        const HRESULT saveHr = library->SaveIfDirty(/*force=*/true, forceRewrite);
        if (FAILED(saveHr)) {
            std::fprintf(stderr, "Error: failed to write %s (hr=0x%08lX).\n",
                         WideToUtf8(targetPath.wstring()).c_str(),
                         static_cast<unsigned long>(saveHr));
            return 1;
        }
        savedToDisk = (saveHr == S_OK);
        savedBytes = library->Telemetry().blobBytes;
    } else {
        std::error_code szEc;
        const uintmax_t fileSz = std::filesystem::file_size(targetPath, szEc);
        if (!szEc && fileSz > sizeof(PipelineCacheHeader)) {
            savedBytes = static_cast<uint64_t>(fileSz - sizeof(PipelineCacheHeader));
        }
    }

    const tsc::PipelineLibraryTelemetry libTel = library ? library->Telemetry() : tsc::PipelineLibraryTelemetry{};
    const tsc::TranslationCacheTelemetry internTel = tsc::SnapshotTranslationCacheTelemetry();
    library.reset();

    if (opts.inspectOnly) {
        std::printf(
            "Inspect: total=%zu cached=%zu missing=%zu failed=%zu skipped=%zu "
            "elapsed=%.2fs blobBytes=%llu path=%s\n",
            targets.size(),
            totalCached,
            totalMissing,
            totalFailed,
            totalSkipped,
            elapsedSec(),
            static_cast<unsigned long long>(savedBytes),
            WideToUtf8(targetPath.wstring()).c_str());
    } else {
        std::printf(
            "Summary: total=%zu compiled=%zu driver_warmed=%zu cached=%zu failed=%zu skipped=%zu "
            "elapsed=%.2fs blobBytes=%llu saved=%s path=%s\n",
            targets.size(),
            totalCompiled,
            totalDriverWarmed,
            totalCached,
            totalFailed,
            totalSkipped,
            elapsedSec(),
            static_cast<unsigned long long>(savedBytes),
            savedToDisk ? "yes" : "unchanged",
            WideToUtf8(targetPath.wstring()).c_str());
    }
    if (warmGfx.dirPresent && !opts.quiet) {
        std::printf(
            "WarmGfx: dir=%s total=%zu valid=%zu invalid=%zu (vs=%zu, mesh=%zu) non_static_sampler=%zu "
            "static_sampler=%zu missing_in_pack=%zu\n",
            warmGfxDirLabel.c_str(),
            warmGfx.totalRecords,
            warmGfx.validRecords,
            warmGfx.invalidRecords,
            warmGfx.vsRecords,
            warmGfx.meshRecords,
            warmGfx.nonStaticSamplerRecords,
            warmGfx.staticSamplerRecords,
            warmGfx.missingFromPack);
    }
    if (!opts.quiet && !opts.driverWorker) {
        const auto ull = [](uint64_t v) noexcept { return static_cast<unsigned long long>(v); };
        std::printf(
            "Timing:  prep=%llu/%lluus(max %lluus) cacheLoad=%llu/%lluus(max %lluus) "
            "coldCompile=%llu/%lluus(max %lluus) | intern(rsHit=%llu rsMiss=%llu planHit=%llu planMiss=%llu)\n",
            ull(libTel.prepare.count), ull(libTel.prepare.totalUs), ull(libTel.prepare.maxUs),
            ull(libTel.cacheLoad.count), ull(libTel.cacheLoad.totalUs), ull(libTel.cacheLoad.maxUs),
            ull(libTel.coldCompile.count), ull(libTel.coldCompile.totalUs), ull(libTel.coldCompile.maxUs),
            ull(internTel.rootSigInternHits), ull(internTel.rootSigInternMisses),
            ull(internTel.computePlanHits), ull(internTel.computePlanMisses));
    }
    if (opts.driverWorker) {
        const auto releaseStart = Clock::now();
        primedSamplerRoots.clear();
        tsc::ReleaseDeviceTranslationCaches(device1.Get());
        device1.Reset();
        const double releaseMs = msSince(releaseStart);
        std::printf("WORKER_TIMING %.3f %.3f %.3f %.3f %.3f\n",
                    deviceMs, primeMs, setupMs, releaseMs, msSince(processStart));
        FILETIME creation{}, exitTime{}, kernel{}, user{};
        if (GetProcessTimes(GetCurrentProcess(), &creation, &exitTime, &kernel, &user)) {
            const auto ticks = [](FILETIME f) {
                return (uint64_t(f.dwHighDateTime) << 32u) | f.dwLowDateTime;
            };
            std::printf("WORKER_CPU %.3f\n", double(ticks(kernel) + ticks(user)) / 10000000.0);
        }
        std::fflush(stdout);
        return (totalFailed || totalSkipped || totalCached + totalDriverWarmed != targets.size()) ? 1 : 0;
    }
    std::fflush(stdout);

    return (totalFailed > 0u && totalCompiled == 0u && totalDriverWarmed == 0u &&
            totalCached == 0u && !opts.inspectOnly) ? 1 : 0;
}

#!/usr/bin/env python3
# Facet 0.4.0 -> iPhone 16 Pro / iOS 27.0.1 (24A446) arm64e 修复补丁器
# 在 Facet 仓库根目录运行：python3 facet_patch.py
# 完全离线、精确字符串替换，每处断言唯一命中，避免 git apply 上下文偏移。
import os, sys

ROOT = os.getcwd()
EDITS = []

# ---------- 1. build.yml：根因，ARCHS=arm64 覆盖了 project.yml 的 arm64e ----------
EDITS.append((
    ".github/workflows/build.yml",
    "-configuration Release -sdk iphoneos ARCHS=arm64 \\",
    "-configuration Release -sdk iphoneos ARCHS=arm64e \\",
    1,
))

# ---------- 2. duo_milestone.m：放宽 arm64/local PAC gate ----------
EDITS.append((
    "Sources/RemoteCall/remotecall/duo_milestone.m",
    """    // An arm64 slice can execute PACIA as a no-op on this device. Reject it
    // before touching the target, even if a future carrier clears the gate.
    if (!krw_duo_pac_self_test(NULL, error)) return NO;""",
    """    // Duo RemoteCall unconditionally switches SpringBoard to NO_PTRAUTH
    // (ARM_MACHINE_THREAD_DISABLE_USER_JOP) and requires canonical NO_PTRAUTH
    // replies, so local PACIA is only needed for the optional signed preflight.
    BOOL hasLocalPAC = krw_duo_pac_self_test(NULL, NULL);""",
    1,
))
EDITS.append((
    "Sources/RemoteCall/remotecall/duo_milestone.m",
    """    if (!RCPreparePACSigner(selfTask, targetRopKey, targetJopKey,
                            &pacSigner, &operationError)) {
        goto cleanup;
    }""",
    """    if (hasLocalPAC) {
        if (!RCPreparePACSigner(selfTask, targetRopKey, targetJopKey,
                                &pacSigner, &operationError)) {
            goto cleanup;
        }
    }""",
    1,
))
EDITS.append((
    "Sources/RemoteCall/remotecall/duo_milestone.m",
    """    RCLog(logger,
          @"RC DUO PAC prepared thread=0x%016llx cooperative=1 self_slide=0x%08x target_slide=0x%08x target_getpid=0x%016llx",
          pacSigner.kernelThread, selfSharedCacheSlide,
          targetSharedCacheSlide, targetGetpid);
    if ([NSProcessInfo.processInfo.arguments containsObject:@"--rc-worker-getpid-preflight"]) {""",
    """    RCLog(logger,
          @"RC DUO PAC prepared thread=0x%016llx cooperative=%d has_local_pac=%d self_slide=0x%08x target_slide=0x%08x target_getpid=0x%016llx",
          pacSigner.kernelThread, hasLocalPAC ? 1 : 0, hasLocalPAC ? 1 : 0,
          selfSharedCacheSlide, targetSharedCacheSlide, targetGetpid);
    if ([NSProcessInfo.processInfo.arguments containsObject:@"--rc-worker-getpid-preflight"]) {
        if (!hasLocalPAC && !krw_duo_pac_self_test(NULL, &operationError)) {
            goto cleanup;
        }""",
    1,
))

# ---------- 3. FacetRemoteCallActions.m：去掉进程外 dlopen，改远程 NSClassFromString ----------
EDITS.append((
    "Sources/RemoteCall/FacetRemoteCallActions.m",
    """// RCDuoClass resolves a class by calling objc_getClass() in *this* process and
// translating the shared-cache address into SpringBoard's mapping. That only
// works for frameworks already loaded here, so SpringBoard's own classes
// (SBIconController, SBHIconManager, …) need their private frameworks dlopen'd
// into Facet first. RCDuoClass preloads Foundation/UIKit/QuartzCore but not
// these; load them once on demand.
static void FacetRCEnsureSpringBoardClasses(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        dlopen("/System/Library/PrivateFrameworks/SpringBoard.framework/SpringBoard",
               RTLD_LAZY | RTLD_LOCAL);
        dlopen("/System/Library/PrivateFrameworks/SpringBoardHome.framework/SpringBoardHome",
               RTLD_LAZY | RTLD_LOCAL);
    });
}
""",
    "",
    1,
))
EDITS.append((
    "Sources/RemoteCall/FacetRemoteCallActions.m",
    """static uint64_t FacetRCClass(RCDuoRemoteContext *remote, const char *name) {
    return RCDuoRemoteLookupClass(remote, name);
}""",
    """// Resolve classes locally when already loaded in the shared cache, and fall
// back to remote NSClassFromString inside SpringBoard for SpringBoard-private
// classes (dlopen'ing SpringBoard.framework outside SpringBoard asserts in
// SBStaticInitializer on iOS 27).
static uint64_t FacetRCClass(RCDuoRemoteContext *remote, const char *name) {
    uint64_t cls = RCDuoRemoteLookupClass(remote, name);
    if (cls) return cls;
    uint64_t str = RCDuoRemoteCreateString(remote, name, NULL);
    if (!str) return 0;
    (void)RCDuoRemoteCallFunction(remote, "NSClassFromString", &str, 1, &cls,
                                  NULL);
    return cls;
}""",
    1,
))
EDITS.append((
    "Sources/RemoteCall/FacetRemoteCallActions.m",
    "    FacetRCEnsureSpringBoardClasses(); // Diagnostic:",
    "    // Diagnostic:",
    1,
))

# ---------- 4. partial.m：国内 CDN 缺 Accept-Ranges 时 1 字节 Range 探测 ----------
EDITS.append((
    "Sources/Terminus/third_party/partial/src/partial.m",
    """    // Check for range support
    NSString* range = [response valueForHTTPHeaderField:@"Accept-Ranges"];
    if (![range isEqualToString:@"bytes"]) {
        log(@"Server does not support range requests!");
        return err(@"Server does not support range requests!");
    }""",
    """    // Check for range support (some CDNs omit Accept-Ranges on HEAD even when 206 Range works)
    NSString* range = [response valueForHTTPHeaderField:@"Accept-Ranges"];
    if (![range isEqualToString:@"bytes"]) {
        NSError* probeError = nil;
        NSData* probe = [self _getBytesInRange:NSMakeRange(0, 1) error:&probeError];
        if (!probe || probe.length == 0) {
            log(@"Server does not support range requests!");
            return err(@"Server does not support range requests!");
        }
    }""",
    1,
))

fail = 0
for rel, old, new, expect in EDITS:
    path = os.path.join(ROOT, rel)
    if not os.path.isfile(path):
        print(f"[MISS] {rel} 不存在"); fail += 1; continue
    s = open(path, encoding="utf-8").read()
    cnt = s.count(old)
    if cnt != expect:
        print(f"[FAIL] {rel}: 期望 {expect} 处匹配，实际 {cnt} 处")
        fail += 1; continue
    open(path, "w", encoding="utf-8").write(s.replace(old, new, expect))
    print(f"[ OK ] {rel}")

if fail:
    print(f"\n{fail} 处失败，已改的文件保持一致，未改的请核对源码版本（需 v0.4.0 / main）。")
    sys.exit(1)
print("\n全部补丁应用成功。接下来编译 arm64e IPA/TIPA。")

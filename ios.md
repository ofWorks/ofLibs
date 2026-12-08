# iOS libs: plain `.a` vs xcframework

Notes on building ofLibs for ofWorks iOS (device + simulator, both arm64).
Related Chalet issue: [chalet-org/chalet#397](https://github.com/chalet-org/chalet/issues/397)
(open, `enhancement`).

## The problem

- iOS device and iOS Simulator on Apple Silicon are both **arm64**, but their object files
  carry different platform tags (`LC_BUILD_VERSION` platform `IOS` vs `IOSSIMULATOR`).
- `lipo` merges slices **by architecture only**, so it can't put two arm64 slices in one
  `.a`. A single fat `.a` for device + simulator is impossible.
- Linking the wrong slice fails with:
  `building for iOS Simulator, but linking in object file built for iOS`.

## Is an xcframework required?

**No.** An xcframework is a folder of per-platform slices plus an `Info.plist` that lets
Xcode choose the right one. Separate folders of plain `.a` files do the same job, as long as
the build picks the right folder for each SDK.

```
lib/ios/libfoo.a            # arm64, iphoneos SDK
lib/iossimulator/libfoo.a   # arm64 (+ x86_64 via lipo for Intel simulators)
```

How each kind of consumer picks a slice:

- **Chalet / ofWorks templates:** treat `ios` and `iossimulator` as two platforms, the same
  way `macos` and `linux64` are already separate.
- **Xcode projects:** conditional build settings (this is what old openFrameworks iOS did):
  ```
  LIBRARY_SEARCH_PATHS[sdk=iphoneos*]        = $(OF_LIBS)/lib/ios
  LIBRARY_SEARCH_PATHS[sdk=iphonesimulator*] = $(OF_LIBS)/lib/iossimulator
  ```

### When an xcframework really is needed

- Swift Package Manager `binaryTarget` only accepts xcframeworks.
- CocoaPods, or dragging the lib into an Xcode project, works much better with one.
- You want one artifact that covers device, simulator, Mac Catalyst and visionOS.

## What Chalet can do today

Per the latest comment on #397, Chalet already builds both slices. **Our test shows this
isn't true for `cmakeProject` targets, and native targets get the wrong simulator platform tag.
See *Test results* below.**

```sh
chalet bundle --os-target-name=iphoneos
chalet bundle --os-target-name=iphonesimulator --arch=universal
```

`--arch=universal` on the simulator gives arm64 + x86_64, the same as ios-cmake's
`SIMULATOR64COMBINED` in the original script. The only thing missing is the final
`xcodebuild -create-xcframework` step, and Chalet doesn't make `.framework` bundles yet
either.

For reference, the script in the issue does three things:
1. CMake + ios-cmake toolchain, `PLATFORM=OS64`: the device slice.
2. CMake + ios-cmake toolchain, `PLATFORM=SIMULATOR64COMBINED`: the simulator slice.
3. `xcodebuild -create-xcframework -library sim/*.a -library ios/*.a -headers include`.

Chalet now covers steps 1 and 2.

### Chalet's iOS support in detail (checked against Chalet 0.8.20, local install)

- **Building: yes.** `--os-target-name` selects the Apple SDK. The binary knows `iphoneos`,
  `iphonesimulator`, `appletvsimulator`, `watchsimulator` and `xrsimulator`, and sets
  `IPHONEOS_DEPLOYMENT_TARGET`. `--os-target-version` sets the minimum OS version.
  Build strategies: `ninja` (default), `makefile`, `native`, or `xcodebuild` (generates an
  Xcode project behind the scenes and builds it with xcodebuild).
- **Exporting: yes.** `chalet export xcode --os-target-name=iphoneos [--open]` writes an
  `.xcodeproj`.
- **Running in the simulator: apparently not.** The binary contains no `simctl` /
  `devicectl` / `ios-deploy` strings, so `chalet run` most likely can't install and launch
  on a simulator or device. Workarounds:
  - `xcrun simctl boot <device>`, `xcrun simctl install booted Foo.app`,
    `xcrun simctl launch booted <bundle.id>`
  - or export to Xcode and run from there (this also handles signing and devices).
- **Making an iOS `.app`: not confirmed.** It would need the right Info.plist, a
  flat bundle layout and signing. That matters for ofWorks apps, not for ofLibs, which only
  ships static libs.

### Test results (2026-11-20, Chalet 0.8.20, Xcode with iOS 27.2 SDK, pugixml)

1. **Xcode must be the active developer dir.** `xcode-select -p` pointed to
   CommandLineTools, which has no iOS SDKs (`xcrun --sdk iphonesimulator` fails). Use
   `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer` (or `sudo xcode-select -s`).
   Chalet also caches compiler paths and SDKs in `.chaletrc`, so delete it after switching.
2. **`--os-target-name` is ignored for `kind: cmakeProject`.** Even with Xcode active,
   `chalet bundle --os-target-name=iphonesimulator` silently produced a **macOS** lib
   (platform 1, `-isysroot MacOSX.sdk -mmacosx-version-min`). Chalet doesn't pass
   `CMAKE_SYSTEM_NAME` / `CMAKE_OSX_SYSROOT` to CMake, and `defines[platform:macos]` still
   matched.
3. **Native Chalet targets get the iOS SDK but the wrong platform tag.** A plain
   `kind: staticLibrary` built with `--os-target-name=iphonesimulator` uses the simulator
   sysroot and `-mios-version-min`, but `-target arm64-apple-darwin` instead of
   `arm64-apple-ios<ver>-simulator`. The result is tagged **platform 2 (iOS device)**, and
   clang warns `-Wincompatible-sysroot`. It would fail to link in a simulator app. The
   default min version (26.6) also seems to come from the host macOS version. **This is a
   Chalet bug worth reporting on #397.**
4. **Workaround that works: pass the CMake iOS settings as `defines`.**
   ```yaml
   defines:
     - CMAKE_SYSTEM_NAME=iOS
     - CMAKE_OSX_SYSROOT=iphonesimulator        # or iphoneos
     - CMAKE_OSX_ARCHITECTURES=arm64;x86_64     # device: arm64
     - CMAKE_OSX_DEPLOYMENT_TARGET=15.0
   ```
   Results, checked with `otool -l` (`LC_BUILD_VERSION`):
   - simulator: arm64 + x86_64, **platform 7 (IOSSIMULATOR)**, minos 15.0 ✅
   - device: arm64, **platform 2 (IOS)**, minos 15.0 ✅
5. **xcframework from those two slices works.** `xcodebuild -create-xcframework` produced
   `ios-arm64/` + `ios-arm64_x86_64-simulator/`, each with `libpugixml.a` and `Headers/`.

6. **Chalet has no iOS selector.** `[:ios]`, `[:iphoneos]`, `[:iphonesimulator]` and
   `[:apple]` all make the yaml fail to parse ("There was an error reading the file").
   `[:macos]` **matches** when building with `--os-target-name=iphonesimulator`. So every
   `[:macos]` block (frameworks, `-mmacosx-version-min`, lib paths) leaks into iOS builds.
7. **The native strategy can't be forced to emit simulator objects.** Chalet puts its own
   `-target arm64-apple-darwin` and `-mios-version-min=<host ver>` *after* the user's
   `compileOptions`, so:
   - `-target arm64-apple-ios15.0-simulator`: overridden, still platform 2
   - `-mios-simulator-version-min=15.0`: ignored, still platform 2
   - `-mtargetos=ios15.0-simulator`: hard error (conflicts with `-mios-version-min`)
8. **`-b xcodebuild` works for the simulator.** `chalet build -t apple-llvm -b xcodebuild
   --os-target-name=iphonesimulator` generates `build/.xcode/<name>.xcodeproj` and produces
   arm64, **platform 7 (IOSSIMULATOR)** ✅. Caveat: `--os-target-version=15.0` was ignored
   and the min version came out as 27.2 (the SDK version). That's fine for local simulator
   work, but it must be fixed before shipping to real devices.
9. Not tested: native `iphoneos` (device) builds. They should be tagged correctly
   (platform 2), but need signing to run on hardware.

Summary for #397 (things to report):
- `--os-target-name` isn't passed to `cmakeProject` targets (no `CMAKE_SYSTEM_NAME` /
  `CMAKE_OSX_SYSROOT`); they silently build for macOS.
- The native strategy uses `-target arm64-apple-darwin` for `iphonesimulator`, so objects get
  the device platform tag (2 instead of 7). It also appends its own flags after user options,
  so this can't be worked around.
- The default `--os-target-version` for iOS comes from the host macOS version (26.6), and
  the xcodebuild strategy ignores it.
- No `[:ios]` / `[:iossimulator]` selector, and `[:macos]` matches iOS builds.
- (Original request) a distribution kind that runs `xcodebuild -create-xcframework`.

In practice: for ofLibs, don't depend on `--os-target-name`. Use per-platform `defines`
(e.g. `defines[platform:ios]` / a separate input file per SDK, or `-i chalet.ios.yaml`)
until Chalet passes the iOS target to CMake projects correctly. Check whether Chalet has
a platform condition that tells `ios` apart from `iossimulator`. If not, use two input
files, or one recipe plus env vars.

## Plan for ofLibs

### Option A: plain `.a` zips (recommended first step)

- Add two matrix entries, both on `macos-26` / `apple-llvm` (the same pin as `macos`).
  Make sure Xcode is selected on the runner, not CommandLineTools. The SDK has to come from
  CMake `defines` (see *Test results*), because the `--os-target-name` flag alone builds
  macOS libs for `cmakeProject`:
  - `ios`: `CMAKE_SYSTEM_NAME=iOS`, `CMAKE_OSX_SYSROOT=iphoneos`, arch `arm64`
  - `iossimulator`: `CMAKE_SYSTEM_NAME=iOS`, `CMAKE_OSX_SYSROOT=iphonesimulator`, arch
    `arm64;x86_64`
- Upload `ofLibs_<lib>_ios.zip` and `ofLibs_<lib>_iossimulator.zip` like any other platform.
- ofWorks picks the zip per SDK. Nothing has to wait for Chalet #397.
- Keep `_build.yml`, `_buildnoemscripten.yml` and `_buildwin.yml` in sync if the default
  matrix changes. iOS should probably be opt-in through `platforms` at first.

### Option B: also publish an xcframework

Add a final macOS job (`needs:` both iOS jobs) that downloads both zips and runs:

```sh
xcodebuild -create-xcframework \
  -library ios/lib/libfoo.a          -headers ios/include \
  -library iossimulator/lib/libfoo.a -headers iossimulator/include \
  -output foo.xcframework
```

Then upload `ofLibs_<lib>_ios.xcframework.zip`.

- **Libs with several `.a` files** (e.g. mango plus its codec deps): either make one
  xcframework per `.a`, or merge them per slice first with
  `libtool -static -o libmango_all.a *.a`. Merging changes what consumers link, so do it only
  together with the matching ofWorks template change.
- **Doing it inside Chalet:** a script/process target in `distribution` might be able to run
  the xcodebuild step locally. Not checked yet.
- **When #397 lands:** replace the extra job with Chalet's native support. The two slice
  builds stay the same.

## Open questions

- Which libs does ofWorks iOS actually need? Start with one small one (zlib-ng or pugixml) as
  a prototype.
- Minimum iOS deployment target (`IPHONEOS_DEPLOYMENT_TARGET`)?
- Do we still need x86_64 simulators (Intel Macs)? If not, drop `--arch=universal` and build
  arm64 only.
- Which release tag do the iOS zips go to: `v2.0`, `braid`, or a new one? Ask before
  changing `version` tags.
- Do any recipes need iOS-specific CMake options (e.g. disabling tools/executables, which
  can't be built for iOS without code signing)?

## Braid on iOS (investigation, 2026-11-20)

> ⚠️ This section describes the private Braid repo (`~/braid`). Braid's AGENTS.md says not
> to publish its design ideas. ofLibs is public, so **don't commit this section here**:
> move it to `~/braid/dev/ios.md` (verdict above the `---8<---` scissor) when it's
> picked up again.

### Verdict

Feasible. The lib side is almost free, and the app side is a port the size of the web one.
Order: (1) build fmt/glm/**dawn** for `iossimulator` in ofLibs with the CMake `defines`
workaround (dawn is the go/no-go test); (2) `braid_platform_ios.mm`, plus a launcher route
built with `-b xcodebuild`, to get `tutorial/01-empty` running in the Simulator; (3) fold it
into braidgen properly once Chalet has iOS selectors.

### Already works, or a one-row change

- **`libs/libs.sh` is platform-generic.** It downloads `ofLibs_<lib>_${PLATFORM}.zip` into
  `libs/<platform>/` and addon `libs/<platform>/`, and takes `--platform`. So
  `libs.sh --platform iossimulator` works as soon as the zips are in the `braid` release.
  Libs the release doesn't publish for a platform are skipped (syphon/rplidar/jolt…).
- **`makeSurface()`** (`core/braid_app.cpp:151`): the Apple branch already uses
  `wgpu::SurfaceSourceMetalLayer`, and a UIKit view's `CAMetalLayer` is the same type.
- **braidgen is table-driven:** `PLATFORM_TUS` (`tools/braidgen.py:338`) and
  `PLATFORM_LIBS` (`:1456`) each need one row.

### How `// platforms:` and lib folders work today

- `// platforms:` is an **addon-only** tag (`addon_platforms()`, `braidgen.py:247`).
  Values: `macos`, `windows`, `linux`. It gates the addon target, and every sketch linking
  it, through a Chalet `condition:`. Examples: braid-serial / braid-cam / braid-rplidar /
  braid-decklink = `macos`; braid-spout / braid-optitrack = `windows`;
  braid-video = `macos, windows`.
- It does **not** choose a libs folder. `PLATFORM_LIBS` does that, keyed by Chalet selector
  (`macos` → `libs/macos`, `windows` → `libs/vs`, `linux` → `libs/linux64`).
- Sketch-level tag `// os: 12` → `--os-target-version` for macOS bundles only.

### Workaround idea: braidgen chooses the folder

Because `[:macos]` matches iOS builds, braidgen can decide at generation time. For an iOS
build it writes the `[:macos]` rows as:
- lib/include paths → `libs/ios` or `libs/iossimulator` instead of `libs/macos`
- platform TU → `braid_platform_ios.mm` instead of `braid_platform.cpp`
- drop `Cocoa`/`IOKit`/`-mmacosx-version-min`; add `UIKit`, `QuartzCore`, `Metal`,
  `Foundation`
- skip addons whose `// platforms:` doesn't include `ios` (no tag = all, so Mac-only
  addons must declare it, or use the `.mm` heuristic)

Make it a **launcher flag** (`braid build --ios` / `--iossim`), not a sketch tag, so one
sketch builds for both. `// platforms:` could gain an `ios` value for addons.
Simulator builds must use `chalet build -b xcodebuild --os-target-name=iphonesimulator`
(see Test results 7–8). Braid's normal `native` strategy produces device-tagged objects.

### Blockers

1. **Chalet can't express iOS** (no selector, `[:macos]` leaks, native strategy
   mis-tags simulator objects). The braidgen workaround plus xcodebuild covers it for now.
2. **RGFW has no iOS backend** (no `TARGET_OS_IPHONE`/UIKit in `RGFW.h`). Needs a new
   `core/braid_platform_ios.mm` straight on UIKit: UIView + CAMetalLayer, touch → mouse
   events, safe-area/scale → `queryBackingScale()`. Precedent: `braid_platform_web.cpp`,
   which skips RGFW and feeds an event queue that `pollEvents()` drains.
3. **The frame loop is inverted.** `run()` is a `while (running_)` loop
   (`braid_app.cpp:~1196`), but iOS owns `main()` via `UIApplicationMain` and drives frames
   from a `CADisplayLink`. The web port already handles a similar loop
   (`#if defined(__EMSCRIPTEN__)`, `webNextFrame()`), so it has a precedent.
4. **Dawn for iOS is untested.** The ofLibs recipe already uses the Metal backend
   (`DAWN_ENABLE_METAL=ON`), so it should be the same build plus the CMake iOS `defines`. But
   it's the heaviest lib and the most likely to break (Dawn's CMake iOS support, the
   googlesource fetch).
5. **Smaller:** `.app` bundle + Info.plist (`CFBundleIdentifier`, `CFBundleExecutable`); for
   the Simulator, `xcrun simctl install booted Foo.app` + `xcrun simctl launch booted <id>`
   needs no signing. `data/` must be copied into the bundle and `output/` must go to the
   app's Documents. Mac-only addons (Syphon, NDI, decklink, serial, ps3eye, cam via
   AVFoundation-macOS paths…) need `// platforms:`.

### Next steps (when resumed)

- [ ] ofLibs: `iossimulator` builds of fmt, glm, dawn using the CMake `defines` (local
      first, with `DEVELOPER_DIR` pointing at Xcode)
- [ ] Post the Chalet findings on #397
- [ ] Braid: `braid_platform_ios.mm` POC + standalone `tools/ios.sh` (or a braidgen iOS
      variant + `-b xcodebuild`) → `tutorial/01-empty` in the Simulator
- [ ] Move this Braid section to `~/braid/dev/ios.md`

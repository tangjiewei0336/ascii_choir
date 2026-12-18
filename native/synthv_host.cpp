// Windows x64, Synthesizer V Studio 1 instrument only. Each run owns a fresh
// plug-in and a private working directory. No interaction with other editors.
#include <string>
#include <stdexcept>
#include <memory>
#define NOMINMAX
#include <windows.h>
#include <algorithm>
#include <vector>
#include <iostream>
#include <fstream>
#include <cmath>
#include "pluginterfaces/base/ibstream.h"
#include "pluginterfaces/base/ipluginbase.h"
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivstprocesscontext.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivsthostapplication.h"
#include "pluginterfaces/gui/iplugview.h"
using namespace Steinberg;
using namespace Steinberg::Vst;
using namespace std;
void check(tresult status) {
    if (status != kResultOk)
        throw runtime_error("VST3 error " + to_string(status));
}
// Owned by the main thread until all plug-in references are released.
#define fixedLifetime                                                                                          \
    uint32 PLUGIN_API addRef() override {                                                                      \
        return 1;                                                                                              \
    }                                                                                                          \
    uint32 PLUGIN_API release() override {                                                                     \
        return 1;                                                                                              \
    }
struct App : IHostApplication, IComponentHandler {
    fixedLifetime tresult PLUGIN_API queryInterface(const TUID id, void **pp) override {
        *pp = nullptr;
        if (!memcmp(id, FUnknown_iid, 16) || !memcmp(id, IHostApplication_iid, 16))
            *pp = static_cast<IHostApplication *>(this);
        if (!memcmp(id, IComponentHandler_iid, 16))
            *pp = static_cast<IComponentHandler *>(this);
        return *pp ? kResultOk : kNoInterface;
    }
    tresult PLUGIN_API getName(String128 name) override {
        memcpy(name, u"ASCII Choir", sizeof(u"ASCII Choir"));
        return kResultOk;
    }
    tresult PLUGIN_API createInstance(TUID, TUID, void **p) override {
        *p = nullptr;
        return kNoInterface;
    }
    tresult PLUGIN_API beginEdit(ParamID) override {
        return kResultOk;
    }
    tresult PLUGIN_API performEdit(ParamID, ParamValue) override {
        return kResultOk;
    }
    tresult PLUGIN_API endEdit(ParamID) override {
        return kResultOk;
    }
    tresult PLUGIN_API restartComponent(int32 flags) override {
        return kResultOk;
    }
};
struct Stream : IBStream {
    vector<char> data;
    int64 pos = 0;
    fixedLifetime tresult PLUGIN_API queryInterface(const TUID id, void **pp) override {
        *pp = nullptr;
        if (!memcmp(id, FUnknown_iid, 16) || !memcmp(id, IBStream_iid, 16))
            *pp = static_cast<IBStream *>(this);
        return *pp ? kResultOk : kNoInterface;
    }
    tresult PLUGIN_API read(void *p, int32 n, int32 *out) override {
        if (!p || n < 0)
            return kInvalidArgument;
        n = static_cast<int32>(min<int64>(n, max<int64>(0, int64(data.size()) - pos)));
        if (n > 0)
            memcpy(p, data.data() + pos, n);
        pos += n;
        if (out)
            *out = n;
        return n ? kResultOk : kResultFalse;
    }
    tresult PLUGIN_API write(void *p, int32 n, int32 *out) override {
        if (!p || n < 0)
            return kInvalidArgument;
        if (pos + n > int64(data.size()))
            data.resize(pos + n);
        memcpy(data.data() + pos, p, n);
        pos += n;
        if (out)
            *out = n;
        return kResultOk;
    }
    tresult PLUGIN_API seek(int64 off, int32 how, int64 *out) override {
        pos = max<int64>(0, (how == 0 ? 0 : how == 1 ? pos : int64(data.size())) + off);
        if (out)
            *out = pos;
        return kResultOk;
    }
    tresult PLUGIN_API tell(int64 *p) override {
        *p = pos;
        return kResultOk;
    }
};
void pump(int ms) {
    auto end = GetTickCount64() + ms;
    do {
        MSG m;
        while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&m);
            DispatchMessageW(&m);
        }
        if (ms)
            MsgWaitForMultipleObjects(0, nullptr, FALSE, 2, QS_ALLINPUT);
    } while (GetTickCount64() < end);
}
constexpr int block = 512, rate = 44100;
struct Buses {
    vector<AudioBusBuffers> buffers;
    vector<vector<float *>> ptr;
    vector<vector<vector<float>>> samples;
    void init(IComponent *c, BusDirection dir) {
        int n = c->getBusCount(kAudio, dir);

        buffers.resize(n);
        ptr.resize(n);
        samples.resize(n);
        for (int i = 0; i < n; i++) {
            BusInfo info{};
            check(c->getBusInfo(kAudio, dir, i, info));
            int nc = info.channelCount;
            samples[i].resize(nc, vector<float>(block, 0));
            for (auto &v : samples[i])
                ptr[i].push_back(v.data());
            buffers[i].numChannels = nc;
            buffers[i].channelBuffers32 = ptr[i].data();
            check(c->activateBus(kAudio, dir, i, true));
        }
    }
};

void snapshot(IComponent *c, const string &file) {
    Stream s;
    check(c->getState(&s));
    ofstream out(file, ios::binary);
    out.write(s.data.data(), s.data.size());
    if (!out)
        throw runtime_error("Failed to save plug-in state");
}

struct Transport {
    Buses inputs, outputs;
    ProcessData data;
    ProcessContext ctx{};
    IAudioProcessor *processor;
    Transport(IComponent *c, IAudioProcessor *a) : processor(a) {
        inputs.init(c, kInput);
        outputs.init(c, kOutput);
        if (outputs.buffers.empty() || outputs.buffers.front().numChannels != 2)
            throw runtime_error("Missing stereo output");
        ProcessSetup setup{kOffline, kSample32, block, rate};
        check(a->setupProcessing(setup));
        data.processMode = kOffline;
        data.symbolicSampleSize = kSample32;
        data.numInputs = int(inputs.buffers.size());
        data.numOutputs = int(outputs.buffers.size());
        data.inputs = inputs.buffers.data();
        data.outputs = outputs.buffers.data();
        data.processContext = &ctx;
        ctx.sampleRate = rate;
        ctx.tempo = 120.;
        ctx.timeSigNumerator = ctx.timeSigDenominator = 4;
    }
    void step(int64 pos, bool playing, int count = block) {
        ctx.state = ProcessContext::kTempoValid | ProcessContext::kTimeSigValid |
                    ProcessContext::kProjectTimeMusicValid | ProcessContext::kBarPositionValid |
                    ProcessContext::kContTimeValid | (playing ? ProcessContext::kPlaying : 0);
        ctx.projectTimeSamples = pos;
        ctx.projectTimeMusic = 2. * pos / rate;
        ctx.barPositionMusic = floor(ctx.projectTimeMusic / 4) * 4;
        data.numSamples = count;
        for (auto &b : outputs.buffers) {
            b.silenceFlags = 0;
            for (int i = 0; i < b.numChannels; i++)
                fill_n(b.channelBuffers32[i], count, 0.f);
        }
        check(processor->process(data));
        ctx.continousTimeSamples += count;
        pump(0);
    }
    void render(const string &stem, int64 frames) {
        // Give synthesis threads time to prerender while the host is stopped.
        auto end = GetTickCount64() + 2000 + min<int64>(15000, frames * 50 / rate);
        while (GetTickCount64() < end) {
            step(0, false);
            pump(10);
        }
        ofstream out(stem + ".raw", ios::binary);
        auto &stereo = outputs.samples.front();
        int64 latency = processor->getLatencySamples();
        for (int64 pos = 0; pos < frames + latency;) {
            int count = int(min<int64>(block, frames + latency - pos));
            step(pos, true, count);
            float mono[block];
            int n = 0;
            for (int i = 0; i < count; i++)
                if (pos + i >= latency)
                    mono[n++] = (stereo[0][i] + stereo[1][i]) * 0.5f;
            out.write((char *)mono, n * sizeof(float));
            if (!out)
                throw runtime_error("Failed to save audio");
            pos += count;
        }
        step(0, false);
    }
};

int wmain(int argc, wchar_t **argv) try {
    if (argc < 3)
        return 2;
    OleInitialize(nullptr);
    auto lib =
        LoadLibraryExW(argv[1], nullptr, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    if (!lib)
        throw runtime_error("Cannot load instrument");
    auto init = (bool (*)())GetProcAddress(lib, "InitDll");
    auto factory = (IPluginFactory * (*)()) GetProcAddress(lib, "GetPluginFactory");
    if (!factory || (init && !init()))
        throw runtime_error("Not a VST3 instrument");
    auto fac = factory();
    if (!fac)
        throw runtime_error("Missing factory");
    App app;
    IComponent *c = nullptr;
    for (int i = 0; i < fac->countClasses(); i++) {
        PClassInfo info;
        check(fac->getClassInfo(i, &info));
        if (!strcmp(info.category, kVstAudioEffectClass) && !strcmp(info.name, "Synthesizer V Studio Plugin")) {
            check(fac->createInstance(info.cid, IComponent_iid, (void **)&c));
            break;
        }
    }
    if (!c)
        throw runtime_error("Missing Synthesizer V Studio 1 instrument");
    auto host = static_cast<IHostApplication *>(&app);
    check(c->initialize(host));
    IAudioProcessor *a = nullptr;
    check(c->queryInterface(IAudioProcessor_iid, (void **)&a));
    IEditController *e = nullptr;
    IConnectionPoint *pc = nullptr, *pe = nullptr;
    if (c->queryInterface(IEditController_iid, (void **)&e) != kResultOk) {
        TUID id;
        check(c->getControllerClassId(id));
        check(fac->createInstance(id, IEditController_iid, (void **)&e));
        check(e->initialize(host));
        check(c->queryInterface(IConnectionPoint_iid, (void **)&pc));
        check(e->queryInterface(IConnectionPoint_iid, (void **)&pe));
        check(pc->connect(pe));
        check(pe->connect(pc));
    }
    check(e->setComponentHandler(&app));
    Transport transport(c, a);
    // Studio 1 applies embedded projects only with an attached editor.
    auto hwnd = CreateWindowExW(0, L"STATIC", L"ASCII Choir", WS_POPUP, 0, 0, 1200, 900, nullptr, nullptr,
                                nullptr, nullptr);
    auto view = e->createView("editor");
    if (!hwnd || !view)
        throw runtime_error("Missing plug-in view");
    check(view->attached(hwnd, kPlatformTypeHWND));
    pump(500);
    snapshot(c, "blank.state");
    ofstream("ready").close();
    auto deadline = GetTickCount64() + 60000;
    while (GetFileAttributesW(L"run") == INVALID_FILE_ATTRIBUTES) {
        if (GetTickCount64() > deadline)
            throw runtime_error("No projects received");
        pump(10);
    }
    // One project per stem keeps the plug-in's master output isolated.
    for (int i = 2; i < argc; i++) {
        string stem = to_string(i - 2);
        ifstream file(stem + ".state", ios::binary);
        Stream s;
        s.data.assign(istreambuf_iterator<char>(file), {});
        if (s.data.empty())
            throw runtime_error("Empty project");
        check(c->setState(&s));
        s.pos = 0;
        auto status = e->setComponentState(&s);
        if (status != kNotImplemented)
            check(status);
        pump(500);
        snapshot(c, stem + ".loaded");
        check(c->setActive(true));
        check(a->setProcessing(true));
        transport.render(stem, _wtoi64(argv[i]));
        check(a->setProcessing(false));
        check(c->setActive(false));
    }
    view->removed();
    view->release();
    DestroyWindow(hwnd);
    e->setComponentHandler(nullptr);
    if (pc && pe) {
        pc->disconnect(pe);
        pe->disconnect(pc);
        pc->release();
        pe->release();
        e->terminate();
    }
    e->release();
    a->release();
    c->terminate();
    c->release();
    fac->release();
    auto finish = (bool (*)())GetProcAddress(lib, "ExitDll");
    if (finish)
        finish();
    FreeLibrary(lib);
    OleUninitialize();
    return 0;
} catch (const exception &e) {
    cerr << e.what() << endl;
    return 1;
}

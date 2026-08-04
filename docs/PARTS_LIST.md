# Raspberry Pi Household Agent Parts List

Last reviewed: 2026-08-02. Amazon links are non-affiliate search links because seller, bundle,
price, and inventory change frequently. Check the exact model, official branding, voltage/plug,
seller, and return policy before purchasing. Official manufacturer links are the source of truth.

## Buy now: minimum useful physical demo

| Part | Recommendation and reason | Amazon |
|---|---|---|
| Control plane | **Raspberry Pi 5, 8 GB.** This is the project's recommended profile and leaves headroom for Home Assistant, SQLite, voice services, and containers while larger models stay on a LAN computer. | [Amazon search](https://www.amazon.com/s?k=official+Raspberry+Pi+5+8GB) |
| Power | **Official Raspberry Pi 27 W USB-C power supply, US version.** Raspberry Pi recommends it for Pi 5 and higher-power USB storage/peripherals. Do not substitute an unverified phone charger. | [Amazon search](https://www.amazon.com/s?k=official+Raspberry+Pi+27W+USB-C+power+supply+US) |
| Cooling/enclosure | **Official Raspberry Pi 5 Case with integrated fan** for the simplest first build. It includes temperature-controlled active cooling. | [Amazon search](https://www.amazon.com/s?k=official+Raspberry+Pi+5+case+fan) |
| Boot storage | **128 GB high-endurance microSD card**, such as Samsung PRO Endurance. The first demo can boot and run here; endurance-oriented flash is preferable to the cheapest card for logs/databases. | [Amazon search](https://www.amazon.com/s?k=Samsung+PRO+Endurance+128GB+microSD) |
| Imaging | **USB 3 microSD reader** if the development computer does not already have one. | [Amazon search](https://www.amazon.com/s?k=USB+3+microSD+card+reader) |
| Network | **Cat6 Ethernet cable** long enough to reach the router/switch. Ethernet is the recommended hub connection. | [Amazon search](https://www.amazon.com/s?k=Cat6+Ethernet+cable) |

Manufacturer evidence:

- [Raspberry Pi 5](https://www.raspberrypi.com/products/raspberry-pi-5/)
- [Official 27 W power supply](https://www.raspberrypi.com/products/27w-power-supply/)
- [Official Pi 5 case](https://www.raspberrypi.com/products/raspberry-pi-5-case/)
- [Raspberry Pi cooling guidance](https://www.raspberrypi.com/documentation/hardware/displays/raspberry-pi-5.html#fan-cases)
- [Samsung PRO Endurance product evidence](https://semiconductor.samsung.com/news-events/news/samsung-unveils-new-pro-endurance-memory-card-optimized-for-surveillance-and-dashboard-cameras/)

This minimum kit is enough to test ARM64 installation, persistence, networking, simulated home
control, Home Assistant connectivity, LAN Ollama, and USB audio later. No monitor, keyboard, smart
device, radio, or microphone is required for the first software validation.

## Recommended later: 24/7 appliance storage

| Part | Recommendation and reason | Amazon |
|---|---|---|
| NVMe bundle | **Official Raspberry Pi SSD Kit, 512 GB** (M.2 HAT+ and 2230 NVMe). It is the straightforward official persistent-storage upgrade. The kit is available in 256/512 GB; 512 GB provides comfortable logs, backups, and model-cache room. | [Amazon search](https://www.amazon.com/s?k=official+Raspberry+Pi+SSD+Kit+512GB) |
| Cooler | **Official Raspberry Pi 5 Active Cooler** when using the standard M.2 HAT+. Official documentation says the standard HAT+ leaves room for it underneath. | [Amazon search](https://www.amazon.com/s?k=official+Raspberry+Pi+5+Active+Cooler) |
| Enclosure | **Pi 5 case explicitly compatible with the standard M.2 HAT+ and Active Cooler.** Verify both clearances in the listing; generic “Pi 5 case” is not enough. | [Amazon search](https://www.amazon.com/s?k=Raspberry+Pi+5+case+M.2+HAT%2B+Active+Cooler+compatible) |
| Power protection | **Small reputable UPS** for the router/Pi power supply, such as an APC 425–600 VA unit. This is optional but more maintainable than an unknown inline USB-C battery board. | [Amazon search](https://www.amazon.com/s?k=APC+small+UPS+600VA) |

The standard M.2 HAT+ can fit above the Active Cooler, but Raspberry Pi says using it with the
official Pi 5 case requires removing the lid and included fan. Do not buy the minimum case and the
NVMe stack expecting every part to fit simultaneously. The [official M.2 HAT+ guide](https://www.raspberrypi.com/documentation/accessories/m2-hat-plus.html)
and [SSD Kit page](https://www.raspberrypi.com/products/ssd-kit/) document the mechanical options.

The current installer does not automatically migrate Docker data from microSD to NVMe. Buy the SSD
when we are ready to test and document that migration rather than assuming installation uses it.

## Voice options: buy after the Pi baseline boots

| Part | Recommendation and reason | Amazon |
|---|---|---|
| Simplest integrated satellite | **Home Assistant Voice Preview Edition.** It has dual microphones, XMOS audio processing, a speaker, physical mute, ESP32-S3, and an open design. It is the least wiring, but our backend still needs a satellite transport adapter. | [Amazon search](https://www.amazon.com/s?k=Home+Assistant+Voice+Preview+Edition) |
| Direct USB development mic | **Seeed ReSpeaker USB 4-Mic Array XVF3000 v3.0.** Choose XVF3000 specifically; Seeed marks its older USB Mic Array EOL and recommends XVF3000. A USB Audio Class device avoids GPIO/HAT driver coupling during first capture tests. | [Amazon search](https://www.amazon.com/s?k=ReSpeaker+XVF3000+v3.0+USB+4-Mic+Array) |
| Audio output | **Small USB-powered speaker with 3.5 mm input** if the selected mic/interface exposes audio out, or a class-compliant USB speaker. | [Amazon search](https://www.amazon.com/s?k=small+USB+powered+3.5mm+speaker) |

Sources: [Home Assistant Voice hardware](https://www.home-assistant.io/voice-pe/),
[fully local Assist pipeline](https://www.home-assistant.io/voice_control/voice_remote_local_assistant/),
and [Seeed ReSpeaker documentation](https://wiki.seeedstudio.com/ReSpeaker-USB-Mic-Array/).
Home Assistant documents fast limited-vocabulary Speech-to-Phrase on Pi-class devices, while
open-ended Whisper can be much slower on a Pi 4. That supports keeping deterministic home voice
local and routing open-ended transcription/inference to stronger LAN hardware when necessary.

Do not buy the DIY ESP32-S3 + I2S microphone + amplifier stack yet unless the goal is hardware
experimentation. It adds wiring, enclosure, echo-cancellation, and power/debug work before the
central voice contract has been proven with a class-compliant USB device.

## Smart-home radios: optional, not required for this demo

| Part | When it is useful | Amazon |
|---|---|---|
| Home Assistant Connect ZBT-2 | Add only when testing real Zigbee **or** Thread devices. It can run one of those networks at a time; it is not required for Wi-Fi devices, the simulator, or LAN Home Assistant. | [Amazon search](https://www.amazon.com/s?k=Home+Assistant+Connect+ZBT-2) |

Official source: [Home Assistant Connect ZBT-2](https://www.home-assistant.io/connect/zbt-2).
Do not order random smart-home devices merely to prove the backend. The first useful real-device
test can be one inexpensive dimmable light already supported by Home Assistant. Matter devices can
be shared across controller fabrics, but Home Assistant recommends Home Assistant OS for its
supported Matter-server path; see the [Matter integration documentation](https://www.home-assistant.io/integrations/matter/).

## Explicitly unnecessary right now

- Raspberry Pi 5 16 GB: not justified for a control plane when large models run on a LAN host.
- AI HAT/NPU: it does not replace the need to qualify model formats, memory, and latency.
- Monitor, keyboard, and micro-HDMI cable: optional recovery tools; headless SSH is the intended
  setup.
- Zigbee/Thread radio or Matter devices: only buy for a specific integration test.
- Multiple microphones/satellites: validate one room and one acoustic chain first.
- Door lock, garage, alarm, or payment hardware: unsafe and unnecessary for early integration.

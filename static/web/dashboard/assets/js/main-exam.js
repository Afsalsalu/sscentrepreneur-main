(function (global) {
    "use strict";

    const MEDIAPIPE_FACE_MESH_CDN =
        "https://cdn.jsdelivr.net/npm/@mediapipe/face_mesh@0.4.1633559619/";
    const FACE_COUNT_EVENT = "face_count_violation";
    const HEAD_EVENT = "head_or_face_obscured";
    const EYES_EVENT = "both_eyes_closed";
    const WARNING_LIMIT = 3;

    function clockNow() {
        if (global.performance && typeof global.performance.now === "function") {
            return global.performance.now();
        }
        return Date.now();
    }

    function distanceBetween(first, second) {
        const dx = (first && first.x || 0) - (second && second.x || 0);
        const dy = (first && first.y || 0) - (second && second.y || 0);
        const dz = (first && first.z || 0) - (second && second.z || 0);
        return Math.sqrt(dx * dx + dy * dy + dz * dz);
    }

    function createContinuousConditionTracker(name, durationMs, onReached, onReset) {
        let startedAt = null;
        let reached = false;
        return {
            update(active, timestamp) {
                if (!active) {
                    if (startedAt !== null && onReset) {
                        onReset({ name, durationMs, timestamp });
                    }
                    startedAt = null;
                    reached = false;
                    return false;
                }
                if (startedAt === null) {
                    startedAt = timestamp;
                }
                if (!reached && timestamp - startedAt >= durationMs) {
                    reached = true;
                    if (onReached) {
                        onReached({ name, durationMs, elapsedMs: timestamp - startedAt, timestamp });
                    }
                }
                return reached;
            },
            reset(timestamp) {
                if (startedAt !== null && onReset) {
                    onReset({ name, durationMs, timestamp });
                }
                startedAt = null;
                reached = false;
            },
            getState() {
                return { startedAt, reached };
            },
        };
    }

    function createRepeatingConditionTracker(name, initialDelayMs, repeatDelayMs, onDue, onReset) {
        let startedAt = null;
        let nextDueAt = null;
        let dueCount = 0;
        return {
            update(active, timestamp) {
                if (!active) {
                    if (startedAt !== null && onReset) {
                        onReset({ name, timestamp, dueCount });
                    }
                    startedAt = null;
                    nextDueAt = null;
                    dueCount = 0;
                    return false;
                }
                if (startedAt === null) {
                    startedAt = timestamp;
                    nextDueAt = timestamp + initialDelayMs;
                }
                while (nextDueAt !== null && timestamp >= nextDueAt) {
                    dueCount += 1;
                    if (onDue) {
                        onDue({
                            name,
                            timestamp,
                            dueCount,
                            immediate: dueCount === 1 && initialDelayMs === 0,
                            elapsedMs: timestamp - startedAt,
                        });
                    }
                    if (!repeatDelayMs) {
                        nextDueAt = null;
                    } else {
                        nextDueAt += repeatDelayMs;
                    }
                }
                return dueCount > 0;
            },
            reset(timestamp) {
                if (startedAt !== null && onReset) {
                    onReset({ name, timestamp, dueCount });
                }
                startedAt = null;
                nextDueAt = null;
                dueCount = 0;
            },
            getState() {
                return { startedAt, nextDueAt, dueCount };
            },
        };
    }

    function createVoiceEpisodeTracker({ threshold, silenceMs, onStart, onEnd }) {
        let active = false;
        let startedAt = null;
        let belowThresholdSince = null;
        return {
            update(rms, timestamp) {
                if (rms >= threshold) {
                    belowThresholdSince = null;
                    if (!active) {
                        active = true;
                        startedAt = timestamp;
                        if (onStart) {
                            onStart({ timestamp, rms });
                        }
                    }
                    return;
                }
                if (!active) {
                    return;
                }
                if (belowThresholdSince === null) {
                    belowThresholdSince = timestamp;
                }
                if (timestamp - belowThresholdSince >= silenceMs) {
                    if (onEnd) {
                        onEnd({ timestamp, durationMs: timestamp - startedAt });
                    }
                    active = false;
                    startedAt = null;
                    belowThresholdSince = null;
                }
            },
            finish(timestamp) {
                if (active && onEnd) {
                    onEnd({ timestamp, durationMs: timestamp - startedAt });
                }
                active = false;
                startedAt = null;
                belowThresholdSince = null;
            },
            isActive() {
                return active;
            },
        };
    }

    function calculateEyeAspectRatio(landmarks, indices) {
        if (!landmarks || indices.some(index => !landmarks[index])) {
            return null;
        }
        const [leftCorner, upperInner, upperOuter, rightCorner, lowerOuter, lowerInner] = indices;
        const horizontal = distanceBetween(landmarks[leftCorner], landmarks[rightCorner]);
        if (!horizontal) {
            return null;
        }
        return (
            distanceBetween(landmarks[upperInner], landmarks[lowerInner]) +
            distanceBetween(landmarks[upperOuter], landmarks[lowerOuter])
        ) / (2 * horizontal);
    }

    function areBothEyesClosed(landmarks, threshold = 0.18) {
        const leftEar = calculateEyeAspectRatio(landmarks, [33, 160, 158, 133, 153, 144]);
        const rightEar = calculateEyeAspectRatio(landmarks, [362, 385, 387, 263, 373, 380]);
        return leftEar !== null && rightEar !== null && leftEar < threshold && rightEar < threshold;
    }

    function isHeadTurnedOrObscured(landmarks) {
        if (!landmarks || !landmarks[1] || !landmarks[33] || !landmarks[263]) {
            return true;
        }
        const leftEye = landmarks[33];
        const rightEye = landmarks[263];
        const nose = landmarks[1];
        const eyeSpan = Math.abs(rightEye.x - leftEye.x);
        const faceWidth = landmarks[234] && landmarks[454]
            ? Math.abs(landmarks[454].x - landmarks[234].x)
            : eyeSpan;
        if (eyeSpan < 0.04 || faceWidth < 0.08) {
            return true;
        }
        const nosePosition = (nose.x - leftEye.x) / eyeSpan;
        return nosePosition < 0.30 || nosePosition > 0.70;
    }

    function measureImageQualityFromData(imageData, width, height) {
        if (!imageData || !imageData.length || !width || !height) {
            return { meanLuma: 0, blurScore: 0, lowLight: true, blurry: true };
        }
        const grayscale = new Float32Array(width * height);
        let lumaTotal = 0;
        for (let index = 0, pixel = 0; index < grayscale.length; index++, pixel += 4) {
            const luma = imageData[pixel] * 0.299 + imageData[pixel + 1] * 0.587 + imageData[pixel + 2] * 0.114;
            grayscale[index] = luma;
            lumaTotal += luma;
        }
        const meanLuma = lumaTotal / grayscale.length;
        let laplacianTotal = 0;
        let laplacianSquaredTotal = 0;
        let samples = 0;
        for (let y = 1; y < height - 1; y++) {
            for (let x = 1; x < width - 1; x++) {
                const index = y * width + x;
                const laplacian = grayscale[index - 1] + grayscale[index + 1] +
                    grayscale[index - width] + grayscale[index + width] - 4 * grayscale[index];
                laplacianTotal += laplacian;
                laplacianSquaredTotal += laplacian * laplacian;
                samples++;
            }
        }
        const laplacianMean = samples ? laplacianTotal / samples : 0;
        const blurScore = samples
            ? laplacianSquaredTotal / samples - laplacianMean * laplacianMean
            : 0;
        return { meanLuma, blurScore, lowLight: meanLuma < 45, blurry: blurScore < 20 };
    }

    function stopStream(stream) {
        if (!stream || typeof stream.getTracks !== "function") {
            return;
        }
        stream.getTracks().forEach(track => {
            if (track && typeof track.stop === "function") {
                track.stop();
            }
        });
    }

    function formatTime(seconds) {
        const minutes = Math.floor(seconds / 60).toString().padStart(2, "0");
        const remainder = (seconds % 60).toString().padStart(2, "0");
        return `${minutes}:${remainder}`;
    }

    function createCountdown(durationSeconds, onTick, onComplete) {
        let remaining = durationSeconds;
        let intervalId = null;
        const tick = () => {
            if (onTick) {
                onTick(remaining);
            }
            if (remaining <= 0) {
                if (intervalId !== null) {
                    global.clearInterval(intervalId);
                    intervalId = null;
                }
                if (onComplete) {
                    onComplete();
                }
                return;
            }
            remaining -= 1;
        };
        return {
            start() {
                if (intervalId === null) {
                    tick();
                    intervalId = global.setInterval(tick, 1000);
                }
            },
            stop() {
                if (intervalId !== null) {
                    global.clearInterval(intervalId);
                    intervalId = null;
                }
            },
            getRemaining() {
                return remaining;
            },
        };
    }

    function createDeadlineCountdown(deadlineAt, onTick, onComplete) {
        const deadline = Date.parse(deadlineAt);
        let intervalId = null;
        let completed = false;
        const tick = () => {
            const remaining = Number.isFinite(deadline)
                ? Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
                : 0;
            if (onTick) {
                onTick(remaining);
            }
            if (remaining <= 0 && !completed) {
                completed = true;
                if (intervalId !== null) {
                    global.clearInterval(intervalId);
                    intervalId = null;
                }
                if (onComplete) {
                    onComplete();
                }
            }
        };
        return {
            start() {
                if (intervalId === null) {
                    tick();
                    if (!completed) {
                        intervalId = global.setInterval(tick, 1000);
                    }
                }
            },
            stop() {
                if (intervalId !== null) {
                    global.clearInterval(intervalId);
                    intervalId = null;
                }
            },
        };
    }

    function isDiagnosticMode() {
        if (!global.location || typeof global.URLSearchParams !== "function") {
            return false;
        }
        const query = new global.URLSearchParams(global.location.search || "");
        return query.get("monitor_diagnostics") === "1" || query.get("monitor_diagnostics") === "true";
    }

    function createMonitor(elements, options = {}) {
        const diagnostic = options.diagnostic === true;
        const state = {
            stream: null,
            audioStream: null,
            audioContext: null,
            analyser: null,
            audioData: null,
            voiceInterval: null,
            faceMesh: null,
            faceMeshBusy: false,
            running: false,
            usableFeed: false,
            rafId: null,
            lastVideoTime: -1,
            lastQualityCheck: 0,
            modelReadyReported: false,
            modelFailureReported: false,
            cameraFailureReported: false,
            setupEvents: new Set(),
            events: [],
        };
        const diagnosticPanel = elements.diagnosticPanel;
        const diagnosticLog = elements.diagnosticLog;

        function diagnosticText(event) {
            return `${new Date(event.createdAt).toISOString()} ${event.type} ${JSON.stringify(event.details)}`;
        }

        function emitEvent(type, details = {}) {
            const event = { type, details, createdAt: new Date().toISOString() };
            state.events.push(event);
            if (state.events.length > 200) {
                state.events.shift();
            }
            if (diagnostic) {
                global.console.info("[MainExam monitoring]", event);
                if (diagnosticPanel) {
                    diagnosticPanel.hidden = false;
                }
                if (diagnosticLog && global.document) {
                    const line = global.document.createElement("div");
                    line.textContent = diagnosticText(event);
                    diagnosticLog.appendChild(line);
                    diagnosticLog.scrollTop = diagnosticLog.scrollHeight;
                }
            }
            if (typeof global.dispatchEvent === "function" && typeof global.CustomEvent === "function") {
                global.dispatchEvent(new global.CustomEvent("main-exam-monitoring", { detail: event }));
            }
            return event;
        }

        function emitSetupEvent(reason, details = {}) {
            if (state.setupEvents.has(reason)) {
                return;
            }
            state.setupEvents.add(reason);
            emitEvent(`setup_${reason}`, { ...details, setup: true });
        }

        function resetFaceConditions(timestamp) {
            state.multiFaceCondition.reset(timestamp);
            state.headCondition.reset(timestamp);
            state.eyesCondition.reset(timestamp);
        }

        function setFeedUsable(value) {
            const usable = Boolean(value);
            if (!usable) {
                resetFaceConditions(clockNow());
            }
            state.usableFeed = usable;
        }

        function markFeedUnavailable(message) {
            setFeedUsable(false);
            if (!state.cameraFailureReported) {
                state.cameraFailureReported = true;
                emitSetupEvent("camera_failure", { message });
            }
        }

        function processFaceResults(results, timestamp = clockNow()) {
            if (!state.modelReadyReported) {
                state.modelReadyReported = true;
                emitEvent("model_ready");
            }
            if (!state.usableFeed) {
                resetFaceConditions(timestamp);
                return;
            }
            const faces = results && Array.isArray(results.multiFaceLandmarks)
                ? results.multiFaceLandmarks
                : [];
            if (faces.length >= 2) {
                state.multiFaceCondition.update(true, timestamp);
                state.headCondition.update(false, timestamp);
                state.eyesCondition.update(false, timestamp);
                return;
            }
            state.multiFaceCondition.update(false, timestamp);
            const oneFace = faces.length === 1;
            const face = oneFace ? faces[0] : null;
            state.headCondition.update(
                state.usableFeed && (!oneFace || isHeadTurnedOrObscured(face)),
                timestamp,
            );
            state.eyesCondition.update(oneFace && areBothEyesClosed(face), timestamp);
        }

        function reportQuality(video) {
            if (!state.usableFeed || !video || !video.videoWidth || !video.videoHeight || !global.document) {
                return;
            }
            const timestamp = clockNow();
            if (timestamp - state.lastQualityCheck < 500) {
                return;
            }
            state.lastQualityCheck = timestamp;
            const canvas = global.document.createElement("canvas");
            const width = 160;
            const height = 120;
            canvas.width = width;
            canvas.height = height;
            const context = canvas.getContext("2d", { willReadFrequently: true });
            if (!context) {
                return;
            }
            try {
                context.drawImage(video, 0, 0, width, height);
                const quality = measureImageQualityFromData(
                    context.getImageData(0, 0, width, height).data, width, height,
                );
                if (quality.lowLight) {
                    emitSetupEvent("low_light", quality);
                }
                if (quality.blurry) {
                    emitSetupEvent("blur", quality);
                }
            } catch (error) {
                emitSetupEvent("camera_failure", { message: String(error) });
            }
        }

        async function detectFrame() {
            if (!state.running) {
                return;
            }
            const video = elements.video;
            const tracksUsable = state.stream && typeof state.stream.getVideoTracks === "function"
                ? state.stream.getVideoTracks().every(track => track.readyState !== "ended")
                : true;
            const usableVideo = Boolean(
                video && video.readyState >= 2 && video.videoWidth && video.videoHeight && tracksUsable,
            );
            if (!usableVideo) {
                markFeedUnavailable("Camera feed is not usable");
            } else if (!state.usableFeed) {
                state.cameraFailureReported = false;
                setFeedUsable(true);
            }
            reportQuality(video);
            if (state.faceMesh && !state.faceMeshBusy && usableVideo &&
                video.currentTime !== state.lastVideoTime) {
                state.lastVideoTime = video.currentTime;
                state.faceMeshBusy = true;
                try {
                    await state.faceMesh.send({ image: video });
                } catch (error) {
                    if (!state.modelFailureReported) {
                        state.modelFailureReported = true;
                        emitSetupEvent("model_load_failure", { message: String(error) });
                    }
                } finally {
                    state.faceMeshBusy = false;
                }
            }
            if (state.running) {
                state.rafId = typeof global.requestAnimationFrame === "function"
                    ? global.requestAnimationFrame(detectFrame)
                    : global.setTimeout(detectFrame, 100);
            }
        }

        function loadFaceMesh() {
            if (typeof global.FaceMesh !== "function") {
                emitSetupEvent("model_load_failure", { message: "MediaPipe FaceMesh is unavailable" });
                return null;
            }
            try {
                const faceMesh = new global.FaceMesh({
                    locateFile: file => `${MEDIAPIPE_FACE_MESH_CDN}${file}`,
                });
                faceMesh.setOptions({
                    maxNumFaces: 4,
                    refineLandmarks: true,
                    minDetectionConfidence: 0.5,
                    minTrackingConfidence: 0.5,
                });
                faceMesh.onResults(processFaceResults);
                return faceMesh;
            } catch (error) {
                emitSetupEvent("model_load_failure", { message: String(error) });
                return null;
            }
        }

        function sampleVoice() {
            if (!state.analyser || !state.audioData) {
                return;
            }
            state.analyser.getByteTimeDomainData(state.audioData);
            let sum = 0;
            for (let index = 0; index < state.audioData.length; index++) {
                const normalised = (state.audioData[index] - 128) / 128;
                sum += normalised * normalised;
            }
            state.voiceCondition.update(Math.sqrt(sum / state.audioData.length), clockNow());
        }

        async function requestMicrophone() {
            if (!global.navigator || !global.navigator.mediaDevices ||
                typeof global.navigator.mediaDevices.getUserMedia !== "function") {
                emitSetupEvent("microphone_unavailable", { message: "getUserMedia is unavailable" });
                return false;
            }
            try {
                state.audioStream = await global.navigator.mediaDevices.getUserMedia({ audio: true });
                const AudioContextClass = global.AudioContext || global.webkitAudioContext;
                if (!AudioContextClass) {
                    stopStream(state.audioStream);
                    state.audioStream = null;
                    emitSetupEvent("microphone_unavailable", { message: "Web Audio API is unavailable" });
                    return false;
                }
                state.audioContext = new AudioContextClass();
                const source = state.audioContext.createMediaStreamSource(state.audioStream);
                state.analyser = state.audioContext.createAnalyser();
                state.analyser.fftSize = 512;
                state.analyser.smoothingTimeConstant = 0.4;
                source.connect(state.analyser);
                state.audioData = new Uint8Array(state.analyser.fftSize);
                state.voiceInterval = global.setInterval(sampleVoice, 100);
                emitEvent("microphone_ready");
                return true;
            } catch (error) {
                stopStream(state.audioStream);
                state.audioStream = null;
                emitSetupEvent("microphone_unavailable", { message: String(error) });
                return false;
            }
        }

        function waitForVideo(video) {
            if (video.readyState >= 2 && video.videoWidth && video.videoHeight) {
                return Promise.resolve();
            }
            return new Promise((resolve, reject) => {
                const timeoutId = global.setTimeout(() => {
                    video.removeEventListener("loadedmetadata", onReady);
                    reject(new Error("Camera did not provide usable video metadata"));
                }, 5000);
                const onReady = () => {
                    global.clearTimeout(timeoutId);
                    video.removeEventListener("loadedmetadata", onReady);
                    resolve();
                };
                video.addEventListener("loadedmetadata", onReady, { once: true });
            });
        }

        async function start() {
            if (state.running) {
                return true;
            }
            if (!global.navigator || !global.navigator.mediaDevices ||
                typeof global.navigator.mediaDevices.getUserMedia !== "function") {
                emitSetupEvent("camera_failure", { message: "getUserMedia is unavailable" });
                return false;
            }
            try {
                state.stream = await global.navigator.mediaDevices.getUserMedia({
                    video: { facingMode: "user" }, audio: false,
                });
                elements.video.srcObject = state.stream;
                elements.video.setAttribute("playsinline", "true");
                await elements.video.play();
                await waitForVideo(elements.video);
                state.usableFeed = true;
                if (elements.container) {
                    elements.container.style.display = "block";
                }
                if (elements.status) {
                    elements.status.textContent = "Camera ready; MediaPipe monitoring started.";
                }
                emitEvent("camera_ready", { width: elements.video.videoWidth, height: elements.video.videoHeight });
                state.faceMesh = loadFaceMesh();
                state.running = true;
                emitEvent("monitoring_started");
                void detectFrame();
                void requestMicrophone();
                return true;
            } catch (error) {
                stop();
                emitSetupEvent("camera_failure", { message: String(error) });
                if (elements.error) {
                    elements.error.style.display = "block";
                }
                if (elements.status) {
                    elements.status.textContent = "Camera access failed.";
                }
                return false;
            }
        }

        function stop() {
            state.running = false;
            state.usableFeed = false;
            if (state.rafId !== null) {
                if (typeof global.cancelAnimationFrame === "function") {
                    global.cancelAnimationFrame(state.rafId);
                } else {
                    global.clearTimeout(state.rafId);
                }
                state.rafId = null;
            }
            if (state.voiceInterval !== null) {
                global.clearInterval(state.voiceInterval);
                state.voiceInterval = null;
            }
            state.voiceCondition.finish(clockNow());
            if (state.audioContext && typeof state.audioContext.close === "function") {
                void state.audioContext.close();
            }
            state.audioContext = null;
            state.analyser = null;
            state.audioData = null;
            stopStream(state.audioStream);
            stopStream(state.stream);
            state.audioStream = null;
            state.stream = null;
            if (elements.video) {
                elements.video.pause();
                elements.video.srcObject = null;
            }
            if (state.faceMesh && typeof state.faceMesh.close === "function") {
                void state.faceMesh.close();
            }
            state.faceMesh = null;
            resetFaceConditions(clockNow());
            emitEvent("monitoring_stopped");
        }

        state.multiFaceCondition = createRepeatingConditionTracker(
            FACE_COUNT_EVENT, 0, 10000,
            details => emitEvent(FACE_COUNT_EVENT, { ...details, continuous: true }),
            details => emitEvent(`${FACE_COUNT_EVENT}_cleared`, details),
        );
        state.headCondition = createRepeatingConditionTracker(
            HEAD_EVENT, 3000, 10000,
            details => emitEvent(HEAD_EVENT, { ...details, continuous: true }),
            details => emitEvent(`${HEAD_EVENT}_cleared`, details),
        );
        state.eyesCondition = createContinuousConditionTracker(
            EYES_EVENT, 5000,
            details => emitEvent(EYES_EVENT, { ...details, continuous: true }),
            details => emitEvent(`${EYES_EVENT}_cleared`, details),
        );
        state.voiceCondition = createVoiceEpisodeTracker({
            threshold: 0.05,
            silenceMs: 800,
            onStart: details => emitEvent("voice_activity_started", { ...details, separateEpisode: true }),
            onEnd: details => emitEvent("voice_activity_ended", { ...details, separateEpisode: true }),
        });

        return {
            start,
            stop,
            requestMicrophone,
            processFaceResults,
            setFeedUsable,
            getEvents: () => state.events.slice(),
            getState: () => ({
                running: state.running,
                usableFeed: state.usableFeed,
                modelReady: state.modelReadyReported,
                setupEvents: Array.from(state.setupEvents),
                multiFaceCondition: state.multiFaceCondition.getState(),
                headCondition: state.headCondition.getState(),
                eyesCondition: state.eyesCondition.getState(),
            }),
        };
    }

    function readCsrfToken() {
        const meta = global.document.querySelector("[name=csrf-token]");
        if (meta && meta.content) {
            return meta.content;
        }
        const match = global.document.cookie.match(/(?:^|; )csrftoken=([^;]*)/);
        return match ? decodeURIComponent(match[1]) : "";
    }

    function verificationFailedPopup() {
        if (global.document.getElementById("malpractice-popup")) {
            return;
        }
        const popup = global.document.createElement("div");
        popup.id = "malpractice-popup";
        popup.className = "monitoring-popup";
        popup.innerHTML = "<p>User verification failed. Your attempt cannot start.</p>";
        const button = global.document.createElement("button");
        button.type = "button";
        button.textContent = "Proceed";
        button.addEventListener("click", () => {
            global.location.href = "/exam/dashboard/";
        });
        popup.appendChild(button);
        global.document.body.appendChild(popup);
    }

    const EVENT_MESSAGES = {
        setup_low_light: "Lighting is too low. Improve the lighting before continuing.",
        setup_blur: "The camera image is blurry. Clean or check the camera lens before continuing.",
        setup_camera_failure: "The camera feed is unavailable. Check camera permission and connection.",
        setup_model_load_failure: "Exam monitoring could not load its camera model. Check the connection and try again.",
        setup_microphone_unavailable: "Voice monitoring is unavailable. Check microphone permission and connection.",
        face_count_violation: "More than one face was detected. Only the candidate may be visible.",
        head_or_face_obscured: "Keep your face directly visible to the camera.",
        both_eyes_closed: "Keep both eyes open while taking the exam.",
        speech_first_episode: "Voice activity was detected. Please remain silent during the exam.",
        speech: "Voice activity was detected again. Please remain silent during the exam.",
    };

    function createMonitoringModal(elements) {
        let opened = false;
        let finalWarning = false;
        let messageParts = [];
        function focusAction() {
            global.setTimeout(() => {
                if (elements.action && opened) {
                    elements.action.focus();
                }
            }, 0);
        }
        function render() {
            if (!elements.modal) {
                return;
            }
            elements.modal.hidden = !opened;
            if (elements.title) {
                elements.title.textContent = finalWarning ? "Final warning" : "Exam monitoring message";
            }
            if (elements.message) {
                elements.message.textContent = messageParts.join(" ");
            }
            if (elements.count) {
                elements.count.textContent = elements.warningCount === null
                    ? "" : `Warnings: ${elements.warningCount}/${WARNING_LIMIT}`;
            }
            if (elements.action) {
                elements.action.textContent = finalWarning ? "Back to Dashboard" : "OK / Continue Exam";
            }
        }
        function open(details) {
            opened = true;
            if (details.finalWarning) {
                finalWarning = true;
            }
            (details.messages || []).forEach(message => {
                if (message && !messageParts.includes(message)) {
                    messageParts.push(message);
                }
            });
            if (!messageParts.length && details.message) {
                messageParts.push(details.message);
            }
            if (typeof details.warningCount === "number") {
                elements.warningCount = details.warningCount;
            }
            render();
            focusAction();
        }
        function close() {
            if (finalWarning) {
                return;
            }
            opened = false;
            messageParts = [];
            render();
        }
        if (elements.action) {
            elements.action.addEventListener("click", event => {
                event.preventDefault();
                if (finalWarning) {
                    global.location.href = "/exam/dashboard/";
                } else {
                    close();
                }
            });
        }
        if (global.document) {
            global.document.addEventListener("keydown", event => {
                if (!opened) {
                    return;
                }
                if (event.key === "Escape") {
                    event.preventDefault();
                    event.stopPropagation();
                    focusAction();
                } else if (event.key === "Tab") {
                    event.preventDefault();
                    focusAction();
                }
            }, true);
            global.document.addEventListener("click", event => {
                if (opened && elements.modal && event.target === elements.modal) {
                    event.preventDefault();
                    event.stopPropagation();
                }
            }, true);
            global.document.addEventListener("focusin", event => {
                if (opened && elements.modal && !elements.modal.contains(event.target)) {
                    focusAction();
                }
            }, true);
        }
        return { open, close, isOpen: () => opened, render };
    }

    function eventReason(event, speechFirstEpisode) {
        if (event.type === "voice_activity_started") {
            return speechFirstEpisode ? "speech" : "speech_first_episode";
        }
        if (event.type.startsWith("setup_")) {
            return event.type;
        }
        if (event.type === FACE_COUNT_EVENT) {
            return "multiple_faces";
        }
        if (event.type === HEAD_EVENT || event.type === EYES_EVENT) {
            return event.type;
        }
        return null;
    }

    function createWarningCoordinator({ monitor, modal, elements, diagnostic }) {
        let warningCount = Number(elements.form.dataset.warningCount || 0);
        let speechEpisodeSeen = false;
        let sequence = 0;
        let pending = [];
        let flushTimer = null;
        let savedReasons = [];
        try {
            savedReasons = JSON.parse(elements.form.dataset.warningReasons || "[]");
        } catch (error) {
            savedReasons = [];
        }
        if (savedReasons.includes("speech_first_episode") || savedReasons.includes("speech")) {
            speechEpisodeSeen = true;
        }
        elements.warningCount = warningCount;

        function queueEvent(event) {
            const isSpeech = event.type === "voice_activity_started";
            const reason = eventReason(event, speechEpisodeSeen);
            if (!reason) {
                return;
            }
            if (isSpeech) {
                speechEpisodeSeen = true;
            }
            pending.push({
                reason,
                increment: isSpeech ? reason === "speech" : !event.type.startsWith("setup_"),
                message: EVENT_MESSAGES[reason] || EVENT_MESSAGES[event.type] || "Please follow the exam monitoring instructions.",
            });
            if (flushTimer === null) {
                flushTimer = global.setTimeout(flush, 0);
            }
        }

        function flush() {
            flushTimer = null;
            if (!pending.length) {
                return;
            }
            const items = pending.splice(0, pending.length);
            const unique = [];
            items.forEach(item => {
                if (!unique.some(existing => existing.reason === item.reason)) {
                    unique.push(item);
                }
            });
            const messages = unique.map(item => item.message).filter((message, index, all) => all.indexOf(message) === index);
            const packet = {
                attempt_id: elements.form.dataset.attemptId,
                warning_key: `${elements.form.dataset.attemptId}:${Date.now()}:${sequence++}`,
                reasons: unique.map(item => item.reason),
                messages,
                increment: unique.some(item => item.increment) ? 1 : 0,
            };
            sendPacket(packet);
        }

        async function sendPacket(packet, retryCount = 0) {
            try {
                const response = await global.fetch(elements.form.dataset.warningUrl, {
                    method: "POST",
                    headers: {
                        "X-CSRFToken": readCsrfToken(),
                        "Content-Type": "application/json",
                    },
                    body: JSON.stringify(packet),
                });
                const data = await response.json();
                if (!response.ok || !data.success) {
                    throw new Error(data.message || "Warning was not accepted");
                }
                warningCount = Number(data.warning_count || 0);
                elements.warningCount = warningCount;
                modal.open({
                    messages: data.expired
                        ? ["Your exam time has expired. The attempt is closed."]
                        : packet.messages,
                    warningCount,
                    finalWarning: Boolean(data.final_warning || data.expired),
                });
                if (data.final_warning || data.expired) {
                    monitor.stop();
                }
            } catch (error) {
                if (retryCount < 3) {
                    global.setTimeout(() => sendPacket(packet, retryCount + 1), 1000);
                    return;
                }
                if (diagnostic) {
                    global.console.error("[MainExam monitoring] warning request failed", error);
                }
                modal.open({
                    messages: ["The monitoring state could not be saved. Check the connection and continue when it is restored."],
                    warningCount,
                });
            }
        }

        function onMonitoringEvent(event) {
            queueEvent(event.detail || event);
        }
        if (typeof global.addEventListener === "function") {
            global.addEventListener("main-exam-monitoring", onMonitoringEvent);
        }
        return {
            getWarningCount: () => warningCount,
            flush,
            destroy() {
                if (typeof global.removeEventListener === "function") {
                    global.removeEventListener("main-exam-monitoring", onMonitoringEvent);
                }
            },
        };
    }

    function bindPage() {
        const elements = {
            initial: global.document.getElementById("initialDiv"),
            startButton: global.document.getElementById("startButton"),
            examSection: global.document.getElementById("examSection"),
            container: global.document.getElementById("video-preview-container"),
            video: global.document.getElementById("video-preview"),
            status: global.document.getElementById("recording-status"),
            error: global.document.getElementById("camera-error-message"),
            retryButton: global.document.getElementById("retry-camera-btn"),
            form: global.document.getElementById("main-exam-form"),
            submitButton: global.document.getElementById("submit-btn"),
            result: global.document.getElementById("result"),
            timer: global.document.querySelector(".timer"),
            diagnosticPanel: global.document.getElementById("monitor-diagnostics"),
            diagnosticLog: global.document.getElementById("monitor-diagnostics-log"),
            modal: global.document.getElementById("monitoring-modal"),
            title: global.document.getElementById("monitoring-modal-title"),
            message: global.document.getElementById("monitoring-modal-message"),
            count: global.document.getElementById("monitoring-modal-count"),
            action: global.document.getElementById("monitoring-modal-action"),
        };
        if (!elements.startButton || !elements.video || !elements.form) {
            return;
        }
        const monitor = createMonitor(elements, { diagnostic: isDiagnosticMode() });
        const modal = createMonitoringModal(elements);
        const coordinator = createWarningCoordinator({ monitor, modal, elements, diagnostic: isDiagnosticMode() });
        global.MainExamMonitoring.instance = monitor;
        let verificationComplete = false;
        let countdown = null;
        let submitting = false;

        function startTimer() {
            if (!elements.timer || countdown) {
                return;
            }
            countdown = createDeadlineCountdown(
                elements.form.dataset.deadline,
                remaining => {
                    elements.timer.textContent = `Time End In - ${formatTime(remaining)}`;
                },
                () => {
                    elements.timer.textContent = "Time End In - 00:00";
                    void submitCurrentAttempt(true);
                },
            );
            countdown.start();
        }

        async function captureImage() {
            let stillStream = null;
            try {
                stillStream = await global.navigator.mediaDevices.getUserMedia({ video: true, audio: false });
                const stillVideo = global.document.createElement("video");
                stillVideo.muted = true;
                stillVideo.playsInline = true;
                stillVideo.srcObject = stillStream;
                await new Promise((resolve, reject) => {
                    stillVideo.onloadedmetadata = resolve;
                    stillVideo.onerror = reject;
                });
                await stillVideo.play();
                const canvas = global.document.createElement("canvas");
                canvas.width = stillVideo.videoWidth;
                canvas.height = stillVideo.videoHeight;
                canvas.getContext("2d").drawImage(stillVideo, 0, 0, canvas.width, canvas.height);
                const blob = await new Promise((resolve, reject) => {
                    canvas.toBlob(value => value ? resolve(value) : reject(new Error("Still image capture failed")), "image/jpeg");
                });
                const formData = new FormData();
                formData.append("captured_image", blob, "image.jpg");
                const response = await global.fetch("/exam/capture_image/", {
                    method: "POST",
                    headers: { "X-CSRFToken": readCsrfToken() },
                    body: formData,
                });
                const data = await response.json();
                if (!data.success) {
                    verificationFailedPopup();
                    return false;
                }
                return true;
            } catch (error) {
                global.console.error("Error sending pre-exam image:", error);
                global.alert("Error occurred while sending the image.");
                global.location.href = "/exam/dashboard/";
                return false;
            } finally {
                stopStream(stillStream);
            }
        }

        async function openExamAfterVerification() {
            const started = await monitor.start();
            if (!started) {
                return;
            }
            elements.initial.style.display = "none";
            elements.examSection.style.display = "block";
            startTimer();
        }

        async function submitCurrentAttempt(isTimeout = false) {
            if (submitting || (!isTimeout && modal.isOpen())) {
                return;
            }
            submitting = true;
            if (elements.submitButton) {
                elements.submitButton.disabled = true;
            }
            const selectedAnswers = global.document.querySelectorAll(".form-check-input:checked");
            if (!isTimeout && !selectedAnswers.length) {
                submitting = false;
                if (elements.submitButton) {
                    elements.submitButton.disabled = false;
                }
                global.alert("Please answer at least one question before submitting.");
                return;
            }
            const formData = new FormData();
            formData.append("attempt_id", elements.form.dataset.attemptId);
            selectedAnswers.forEach(input => formData.append(input.name, input.value));
            try {
                const response = await global.fetch(elements.form.dataset.submitUrl, {
                    method: "POST",
                    headers: { "X-CSRFToken": readCsrfToken() },
                    body: formData,
                });
                const data = await response.json();
                if (data.success) {
                    if (countdown) {
                        countdown.stop();
                    }
                    monitor.stop();
                    elements.result.innerHTML = `<div class="alert alert-success">Your score is: ${data.score}. You ${data.pass_exam ? "passed" : "failed"} the exam.</div>`;
                    global.setTimeout(() => {
                        global.location.href = data.redirect_url;
                    }, 800);
                } else {
                    elements.result.innerHTML = `<div class="alert alert-danger">Error: ${data.message}</div>`;
                    submitting = false;
                    if (elements.submitButton) {
                        elements.submitButton.disabled = false;
                    }
                }
            } catch (error) {
                global.console.error("Error submitting exam:", error);
                elements.result.innerHTML = "<div class=\"alert alert-danger\">There was an error processing your request. Please try again.</div>";
                submitting = false;
                if (elements.submitButton) {
                    elements.submitButton.disabled = false;
                }
            }
        }

        elements.startButton.addEventListener("click", async event => {
            event.preventDefault();
            if (elements.startButton.disabled) {
                return;
            }
            elements.startButton.disabled = true;
            elements.startButton.textContent = "Processing...";
            if (global.document.documentElement.requestFullscreen) {
                void global.document.documentElement.requestFullscreen().catch(() => {});
            }
            try {
                if (!verificationComplete) {
                    verificationComplete = await captureImage();
                    if (!verificationComplete) {
                        return;
                    }
                }
                await openExamAfterVerification();
            } finally {
                elements.startButton.disabled = false;
                elements.startButton.textContent = "Start Exam";
            }
        });

        elements.retryButton?.addEventListener("click", async event => {
            event.preventDefault();
            if (!verificationComplete) {
                return;
            }
            elements.error.style.display = "none";
            await openExamAfterVerification();
        });

        global.document.querySelectorAll(".question-nav-item").forEach(item => {
            item.addEventListener("click", event => {
                event.preventDefault();
                if (modal.isOpen()) {
                    return;
                }
                const targetId = item.dataset.target || `#question_${item.dataset.id}`;
                global.document.querySelectorAll(".question-card").forEach(card => {
                    card.classList.toggle("active", card.id === targetId.substring(1));
                });
                global.document.querySelectorAll(".question-nav-item").forEach(navItem => {
                    navItem.classList.toggle("active", navItem === item);
                });
            });
        });

        global.document.querySelectorAll(".form-check-input").forEach(input => {
            input.addEventListener("change", event => {
                if (modal.isOpen()) {
                    event.preventDefault();
                    input.checked = !input.checked;
                    return;
                }
                const questionId = input.name.split("_")[1];
                const navItem = global.document.querySelector(`.question-nav-item[data-id="${questionId}"]`);
                if (navItem) {
                    navItem.classList.add("answered");
                    navItem.classList.remove("unanswered");
                }
            });
        });

        elements.form.addEventListener("submit", event => {
            event.preventDefault();
            void submitCurrentAttempt(false);
        });

        global.addEventListener("pagehide", () => {
            if (countdown) {
                countdown.stop();
            }
            coordinator.destroy();
            monitor.stop();
        }, { once: true });
    }

    global.MainExamMonitoring = {
        createContinuousConditionTracker,
        createRepeatingConditionTracker,
        createVoiceEpisodeTracker,
        calculateEyeAspectRatio,
        areBothEyesClosed,
        isHeadTurnedOrObscured,
        measureImageQualityFromData,
        stopStream,
        createCountdown,
        createDeadlineCountdown,
        createMonitor,
        instance: null,
    };

    if (typeof global.document !== "undefined") {
        global.document.addEventListener("DOMContentLoaded", bindPage);
    }
}(typeof window !== "undefined" ? window : globalThis));

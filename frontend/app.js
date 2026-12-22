(() => {
  "use strict";

  const form = document.getElementById("extract-form");
  const urlInput = document.getElementById("url-input");
  const clearBtn = document.getElementById("clear-btn");
  const submitBtn = document.getElementById("submit-btn");
  const submitSpinner = document.getElementById("submit-spinner");
  const submitText = document.getElementById("submit-text");

  const errorBanner = document.getElementById("error-banner");
  const errorMessage = document.getElementById("error-message");

  const resultCard = document.getElementById("result-card");
  const mediaBadge = document.getElementById("media-badge");
  const resultTitle = document.getElementById("result-title");
  const downloadMp3Btn = document.getElementById("download-mp3-btn");
  const downloadZipBtn = document.getElementById("download-zip-btn");

  const audioSection = document.getElementById("audio-section");
  const audioPlayer = document.getElementById("audio-player");

  const imagesSection = document.getElementById("images-section");
  const imageCount = document.getElementById("image-count");
  const imageGrid = document.getElementById("image-grid");
  const emptyMediaNote = document.getElementById("empty-media-note");

  const ALLOWED_TYPES = new Set(["slideshow", "audio_only", "video"]);
  const TYPE_LABELS = {
    slideshow: "Slideshow",
    audio_only: "Audio only",
    video: "Video",
  };

  let currentSourceUrl = "";
  let currentTitle = "";
  let currentAudioUrl = "";
  let audioFallbackUsed = false;

  function isSafeHttpUrl(raw) {
    if (typeof raw !== "string" || !raw.trim()) return false;
    try {
      const parsed = new URL(raw);
      return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch {
      return false;
    }
  }

  function makeSlug(text) {
    const base = (text || "tiktok-media")
      .toString()
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 60);
    return base || "tiktok-media";
  }

  function buildDownloadUrl(mode, targetUrl, title) {
    const params = new URLSearchParams({
      mode,
      url: targetUrl,
      title: makeSlug(title),
    });
    return `/api/download?${params.toString()}`;
  }

  function setLoading(isLoading) {
    urlInput.disabled = isLoading;
    submitBtn.disabled = isLoading;
    clearBtn.disabled = isLoading;
    submitSpinner.hidden = !isLoading;
    submitText.textContent = isLoading ? "Đang xử lý..." : "Lấy dữ liệu";
  }

  function showError(message) {
    errorMessage.textContent = message || "Đã xảy ra lỗi. Vui lòng thử lại.";
    errorBanner.hidden = false;
  }

  function hideError() {
    errorMessage.textContent = "";
    errorBanner.hidden = true;
  }

  function resetResult() {
    resultCard.hidden = true;
    mediaBadge.textContent = "";
    mediaBadge.className = "badge";
    resultTitle.textContent = "";

    downloadMp3Btn.disabled = true;
    downloadMp3Btn.hidden = true;
    downloadZipBtn.disabled = true;
    downloadZipBtn.hidden = true;

    audioPlayer.pause();
    audioPlayer.removeAttribute("src");
    audioPlayer.load();
    audioSection.hidden = true;

    imageGrid.replaceChildren();
    imageCount.textContent = "";
    imagesSection.hidden = true;
    emptyMediaNote.hidden = true;

    currentSourceUrl = "";
    currentTitle = "";
    currentAudioUrl = "";
    audioFallbackUsed = false;
  }

  function updateClearButton() {
    clearBtn.hidden = urlInput.value.length === 0;
  }

  function renderResult(data, sourceUrl) {
    const type = ALLOWED_TYPES.has(data.type) ? data.type : "video";
    const title = typeof data.title === "string" && data.title.trim() ? data.title.trim() : "Bài viết TikTok";
    const images = Array.isArray(data.images) ? data.images.filter(isSafeHttpUrl) : [];
    const audioUrl = isSafeHttpUrl(data.audio_url) ? data.audio_url : "";

    currentSourceUrl = sourceUrl;
    currentTitle = title;
    currentAudioUrl = audioUrl;
    audioFallbackUsed = false;

    mediaBadge.textContent = TYPE_LABELS[type] || type;
    mediaBadge.className = `badge badge-${type}`;
    resultTitle.textContent = title;

    if (audioUrl) {
      audioPlayer.src = audioUrl;
      audioSection.hidden = false;
      downloadMp3Btn.hidden = false;
      downloadMp3Btn.disabled = false;
    } else {
      audioSection.hidden = true;
      downloadMp3Btn.hidden = true;
      downloadMp3Btn.disabled = true;
    }

    imageGrid.replaceChildren();
    if (images.length > 0) {
      imageCount.textContent = `${images.length} ảnh`;
      const fragment = document.createDocumentFragment();
      const slug = makeSlug(title);

      images.forEach((imgUrl, idx) => {
        const card = document.createElement("article");
        card.className = "image-card";

        const thumbWrap = document.createElement("div");
        thumbWrap.className = "image-thumb-wrap";

        const img = document.createElement("img");
        img.className = "image-thumb";
        img.src = imgUrl;
        img.alt = `${title} - ảnh ${idx + 1}`;
        img.loading = "lazy";
        img.referrerPolicy = "no-referrer";
        img.addEventListener("error", () => {
          if (img.dataset.fallbackUsed) return;
          img.dataset.fallbackUsed = "1";
          img.src = buildDownloadUrl("img", imgUrl, `preview-${idx}`);
        });
        thumbWrap.appendChild(img);

        const footer = document.createElement("div");
        footer.className = "image-card-footer";

        const label = document.createElement("span");
        label.className = "image-index";
        label.textContent = `Ảnh ${idx + 1}`;

        const dlLink = document.createElement("a");
        dlLink.className = "btn btn-secondary btn-sm";
        dlLink.href = buildDownloadUrl("img", imgUrl, `${slug}-${idx + 1}`);
        dlLink.setAttribute("download", `${slug}-${idx + 1}.jpg`);
        dlLink.textContent = "Tải ảnh";

        footer.appendChild(label);
        footer.appendChild(dlLink);

        card.appendChild(thumbWrap);
        card.appendChild(footer);
        fragment.appendChild(card);
      });

      imageGrid.appendChild(fragment);
      imagesSection.hidden = false;
      downloadZipBtn.hidden = false;
      downloadZipBtn.disabled = false;
    } else {
      imagesSection.hidden = true;
      downloadZipBtn.hidden = true;
      downloadZipBtn.disabled = true;
    }

    emptyMediaNote.hidden = Boolean(audioUrl) || images.length > 0;
    resultCard.hidden = false;
  }

  function triggerDownload(url) {
    const link = document.createElement("a");
    link.href = url;
    link.rel = "noopener noreferrer";
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  audioPlayer.addEventListener("error", () => {
    if (!currentAudioUrl || audioFallbackUsed) return;
    audioFallbackUsed = true;
    audioPlayer.src = buildDownloadUrl("mp3", currentAudioUrl, currentTitle);
  });

  downloadMp3Btn.addEventListener("click", () => {
    if (!currentAudioUrl) return;
    triggerDownload(buildDownloadUrl("mp3", currentAudioUrl, currentTitle));
  });

  downloadZipBtn.addEventListener("click", () => {
    if (!currentSourceUrl) return;
    triggerDownload(buildDownloadUrl("zip", currentSourceUrl, currentTitle));
  });

  urlInput.addEventListener("input", updateClearButton);

  clearBtn.addEventListener("click", () => {
    urlInput.value = "";
    updateClearButton();
    hideError();
    resetResult();
    urlInput.focus();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const rawUrl = urlInput.value.trim();

    hideError();
    resetResult();

    if (!rawUrl) {
      showError("Vui lòng dán liên kết TikTok.");
      urlInput.focus();
      return;
    }

    if (!isSafeHttpUrl(rawUrl)) {
      showError("Liên kết không hợp lệ. Vui lòng nhập URL bắt đầu bằng http:// hoặc https://.");
      urlInput.focus();
      return;
    }

    setLoading(true);
    try {
      const response = await fetch("/api/extract", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: rawUrl }),
      });

      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }

      if (!response.ok || (data && data.error)) {
        const msg =
          (data && typeof data.error === "string" && data.error) ||
          `Không thể lấy dữ liệu (mã lỗi ${response.status}).`;
        showError(msg);
        return;
      }

      if (!data || typeof data !== "object") {
        showError("Phản hồi từ máy chủ không hợp lệ.");
        return;
      }

      renderResult(data, rawUrl);
    } catch {
      showError("Không thể kết nối đến máy chủ. Vui lòng thử lại sau.");
    } finally {
      setLoading(false);
    }
  });

  updateClearButton();
})();

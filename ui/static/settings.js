// ui/settings.js - Dynamic Model Discovery & Settings Integration

function escapeSettingsHtml(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function safeSettingsHttpUrl(rawUrl) {
  const s = String(rawUrl || '').trim();
  if (!s) return '';
  try {
    const parsed = new URL(s);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.href;
    }
  } catch (_) {}
  return '';
}

// Reading startup settings to UI:
function loadStartupSettings(config) {
  config = config || {};
  const bootEl = document.getElementById('toggle-boot-startup');
  if (bootEl && config.boot_on_startup !== undefined) {
    bootEl.checked = Boolean(config.boot_on_startup);
  }
  const minEl = document.getElementById('toggle-start-minimized');
  if (minEl && config.start_minimized !== undefined) {
    minEl.checked = Boolean(config.start_minimized);
  }
  const autoUpdEl = document.getElementById('toggle-auto-check-updates');
  if (autoUpdEl) {
    autoUpdEl.checked = config.auto_check_updates !== undefined ? Boolean(config.auto_check_updates) : true;
  }
  if (config.app_version) {
    const label = `${config.app_channel || 'Alpha'} v${config.app_version}`;
    const verEl = document.getElementById('appVersionDisplay');
    if (verEl) verEl.textContent = label;
    const tagEl = document.getElementById('hudVersionTag');
    if (tagEl) tagEl.textContent = label;
  }
}

// Function to sort models chronologically with newest models at the top
function sortModelsChronologically(models) {
  if (!Array.isArray(models)) return [];
  const list = [...models];

  function getModelKey(model) {
    const id = ((model && model.id) || String(model || '')).toLowerCase();

    // 1. Semantic version e.g. 3.8, 3.1, 2.5, 2.0, 1.5, 1.0
    const verMatch = id.match(/(\d+)\.(\d+)(?:\.(\d+))?/);
    let major = 0, minor = 0, patch = 0;
    if (verMatch) {
      major = parseInt(verMatch[1], 10);
      minor = parseInt(verMatch[2], 10);
      patch = verMatch[3] ? parseInt(verMatch[3], 10) : 0;
    } else if (id.includes('gemini-exp')) {
      major = 1;
      minor = 99;
    } else {
      const singleVer = id.match(/gemini-(\d+)/);
      if (singleVer) major = parseInt(singleVer[1], 10);
    }

    // 2. Date score (e.g. 2025-02-05, 02-05, 1206)
    let dateScore = 0;
    const fullDate = id.match(/(202[4-9])[-_]?(\d{2})[-_]?(\d{2})/);
    if (fullDate) {
      dateScore = parseInt(fullDate[1] + fullDate[2] + fullDate[3], 10);
    } else {
      const mdMatch = id.match(/[-_](\d{2})[-_](\d{2})\b/);
      if (mdMatch) {
        dateScore = parseInt(mdMatch[1] + mdMatch[2], 10);
      } else {
        const num4 = id.match(/[-_](0[1-9]|1[0-2])([0-3][0-9])\b/);
        if (num4) {
          dateScore = parseInt(num4[1] + num4[2], 10);
        }
      }
    }

    // 3. Checkpoint / revision / alias score
    let checkpointScore = 0;
    const revMatch = id.match(/[-_](00\d)\b/);
    if (id.includes('latest')) {
      checkpointScore = 9999;
    } else if (id.includes('argon')) {
      checkpointScore = 9000;
    } else if (revMatch) {
      checkpointScore = parseInt(revMatch[1], 10);
    } else if (id.includes('preview') || id.includes('exp')) {
      checkpointScore = 500;
    }

    return { major, minor, patch, dateScore, checkpointScore, id };
  }

  return list.sort((a, b) => {
    const ka = getModelKey(a);
    const kb = getModelKey(b);
    if (ka.major !== kb.major) return kb.major - ka.major;
    if (ka.minor !== kb.minor) return kb.minor - ka.minor;
    if (ka.patch !== kb.patch) return kb.patch - ka.patch;
    if (ka.dateScore !== kb.dateScore) return kb.dateScore - ka.dateScore;
    if (ka.checkpointScore !== kb.checkpointScore) return kb.checkpointScore - ka.checkpointScore;
    return kb.id.localeCompare(ka.id);
  });
}

// Base default options for Primary (Tier 1), Tier 2 Moderate (Helium), and Tier 3 Heavy (Neon / Carbon) models
const DEFAULT_CHAT_MODELS = [
  { id: "gemini-live-1", display_name: "Gemini Live 1" },
  { id: "custom", display_name: "Custom" }
];

const DEFAULT_MODERATE_MODELS = [
  { id: "gemini-helium", display_name: "Gemini Helium" },
  { id: "custom", display_name: "Custom" }
];

const DEFAULT_HEAVY_MODELS = [
  { id: "gemini-4-neon", display_name: "Gemini Neon (Default)" },
  { id: "gemini-4-carbon", display_name: "Gemini Carbon" },
  { id: "custom", display_name: "Custom" }
];

const DEFAULT_TTRPG_MODELS = [
  { id: "gemini-3.8-flash", display_name: "Gemini 3.8 Flash (Fastest)" },
  { id: "gemini-helium", display_name: "Gemini Helium (Default)" },
  { id: "gemini-4-neon", display_name: "Gemini Neon" },
  { id: "custom", display_name: "Custom" }
];

const DEFAULT_IMAGE_MODELS = [
  { id: "gemini-nano-banana-3", display_name: "Gemini Nano Banana 3 (Default)" },
  { id: "gemini-3-pro-image", display_name: "Gemini 3 Pro Image" },
  { id: "custom", display_name: "Custom" }
];

const IMAGE_RESOLUTION_KEYS = ['1K', '2K', '4K'];

function formatImageResolutionBadge(resKey, modelId) {
  const res = String(resKey || '1K').toUpperCase();
  const isPro = String(modelId || '').toLowerCase().includes('pro-image');
  const priceMap = isPro
    ? { '1K': '~$0.134/img', '2K': '~$0.134/img', '4K': '~$0.240/img' }
    : { '1K': '~3.4¢/img', '2K': '~5.0¢/img', '4K': '~11.3¢/img' };
  const label = priceMap[res] || priceMap['1K'];
  return `${res} (${label})`;
}

window.syncImageTogglePills = function(chatEnabled, docEnabled) {
  if (typeof chatEnabled === 'boolean') {
    ['chat-images-toggle', 'project-chat-images-toggle', 'toggle-settings-chat-images'].forEach(id => {
      const el = document.getElementById(id);
      if (el && el.checked !== chatEnabled) el.checked = chatEnabled;
    });
  }
  if (typeof docEnabled === 'boolean') {
    ['chat-doc-visuals-toggle', 'project-doc-visuals-toggle', 'toggle-settings-doc-images'].forEach(id => {
      const el = document.getElementById(id);
      if (el && el.checked !== docEnabled) el.checked = docEnabled;
    });
  }
};

function syncImageSettingsToUI(currentConfig) {
  currentConfig = currentConfig || {};
  const api = currentConfig.api || {};
  const imgEl = document.getElementById('select-image-model');
  const imgCustomGroup = document.getElementById('image-custom-model-group');
  const imgCustomInput = document.getElementById('input-image-custom-model');
  const imgSlider = document.getElementById('slider-image-resolution');
  const imgValBadge = document.getElementById('val-image-resolution');
  const maxDocEl = document.getElementById('input-max-doc-images');
  const maxPptxEl = document.getElementById('input-max-pptx-images');

  const rawModel = String(currentConfig.image_model_endpoint || api.image_model_id || 'gemini-nano-banana-3').trim();
  if (imgEl) {
    const presetOpts = [...imgEl.options].map(o => o.value).filter(v => v !== 'custom');
    if (presetOpts.includes(rawModel)) {
      imgEl.value = rawModel;
      if (imgCustomGroup) imgCustomGroup.style.display = 'none';
    } else {
      imgEl.value = 'custom';
      if (imgCustomGroup) imgCustomGroup.style.display = 'block';
      if (imgCustomInput) imgCustomInput.value = rawModel !== 'custom' ? rawModel : '';
    }
  }

  const rawRes = String(currentConfig.image_resolution || api.image_resolution || '1K').trim().toUpperCase();
  const resIdx = Math.max(0, IMAGE_RESOLUTION_KEYS.indexOf(rawRes));
  if (imgSlider) imgSlider.value = String(resIdx);
  if (imgValBadge) imgValBadge.textContent = formatImageResolutionBadge(IMAGE_RESOLUTION_KEYS[resIdx], rawModel);

  const chatEn = currentConfig.chat_images_enabled !== undefined
    ? Boolean(currentConfig.chat_images_enabled)
    : Boolean(api.chat_images_enabled ?? false);
  const docEn = currentConfig.doc_images_enabled !== undefined
    ? Boolean(currentConfig.doc_images_enabled)
    : Boolean(api.doc_images_enabled ?? true);
  window.syncImageTogglePills(chatEn, docEn);

  const maxDoc = Math.max(1, Math.min(8, parseInt(currentConfig.max_doc_images ?? api.max_doc_images ?? 3, 10) || 3));
  const maxPptx = Math.max(1, Math.min(12, parseInt(currentConfig.max_pptx_images ?? api.max_pptx_images ?? 5, 10) || 5));
  if (maxDocEl) maxDocEl.value = String(maxDoc);
  if (maxPptxEl) maxPptxEl.value = String(maxPptx);
}

function readImageSettingsFromUI(fallbackConfig) {
  fallbackConfig = fallbackConfig || {};
  const api = fallbackConfig.api || {};
  const imgEl = document.getElementById('select-image-model');
  const imgCustomInput = document.getElementById('input-image-custom-model');
  const imgSlider = document.getElementById('slider-image-resolution');
  const settingsChatEl = document.getElementById('toggle-settings-chat-images');
  const settingsDocEl = document.getElementById('toggle-settings-doc-images');
  const maxDocEl = document.getElementById('input-max-doc-images');
  const maxPptxEl = document.getElementById('input-max-pptx-images');

  let imageModelVal = fallbackConfig.image_model_endpoint || api.image_model_id || 'gemini-nano-banana-3';
  if (imgEl) {
    if (imgEl.value === 'custom') {
      const typed = (imgCustomInput ? imgCustomInput.value : '').trim();
      imageModelVal = typed || 'gemini-nano-banana-3';
    } else if (imgEl.value) {
      imageModelVal = imgEl.value;
    }
  }
  const imageResolution = imgSlider
    ? (IMAGE_RESOLUTION_KEYS[parseInt(imgSlider.value, 10)] || '1K')
    : (fallbackConfig.image_resolution || api.image_resolution || '1K');
  const chatImagesEnabled = settingsChatEl
    ? Boolean(settingsChatEl.checked)
    : Boolean(fallbackConfig.chat_images_enabled ?? api.chat_images_enabled ?? false);
  const docImagesEnabled = settingsDocEl
    ? Boolean(settingsDocEl.checked)
    : Boolean(fallbackConfig.doc_images_enabled ?? api.doc_images_enabled ?? true);
  const maxDocImages = maxDocEl
    ? Math.max(1, Math.min(8, parseInt(maxDocEl.value, 10) || 3))
    : Math.max(1, Math.min(8, parseInt(fallbackConfig.max_doc_images ?? api.max_doc_images ?? 3, 10) || 3));
  const maxPptxImages = maxPptxEl
    ? Math.max(1, Math.min(12, parseInt(maxPptxEl.value, 10) || 5))
    : Math.max(1, Math.min(12, parseInt(fallbackConfig.max_pptx_images ?? api.max_pptx_images ?? 5, 10) || 5));

  return {
    imageModelVal,
    imageResolution,
    chatImagesEnabled,
    docImagesEnabled,
    maxDocImages,
    maxPptxImages
  };
}

const REASONING_LEVEL_KEYS = ['low', 'medium', 'high', 'xhigh'];
const REASONING_LEVEL_LABELS = ['Low', 'Medium', 'High', 'Extra'];

function levelKeyToIndex(levelKey, defaultIndex = 1) {
  const clean = String(levelKey || '').trim().toLowerCase();
  if (clean === 'low') return 0;
  if (clean === 'medium') return 1;
  if (clean === 'high') return 2;
  if (clean === 'xhigh' || clean === 'extra') return 3;
  return defaultIndex;
}

function indexToLevelKey(idx, defaultKey = 'medium') {
  const n = parseInt(idx, 10);
  return REASONING_LEVEL_KEYS[n] || defaultKey;
}

function indexToLevelLabel(idx, defaultLabel = 'Medium') {
  const n = parseInt(idx, 10);
  return REASONING_LEVEL_LABELS[n] || defaultLabel;
}

function splitEndpointProfile(rawEndpoint, defaultBase, defaultLevel) {
  const raw = String(rawEndpoint || '').trim();
  if (!raw) return { base: defaultBase, level: defaultLevel };
  if (raw.includes(':')) {
    const parts = raw.split(':');
    const base = parts[0].trim() || defaultBase;
    let lvl = (parts.slice(1).join(':') || '').trim().toLowerCase();
    if (lvl === 'extra') lvl = 'xhigh';
    if (!REASONING_LEVEL_KEYS.includes(lvl)) lvl = defaultLevel;
    return { base, level: lvl };
  }
  return { base: raw, level: defaultLevel };
}

function wireTierEndpointControls() {
  const primaryEl = document.getElementById('select-primary-model');
  const primaryCustomGroup = document.getElementById('primary-custom-model-group');
  const primaryCustomInput = document.getElementById('input-primary-custom-model');
  if (primaryEl && !primaryEl.dataset.wiredCustomToggle) {
    primaryEl.dataset.wiredCustomToggle = 'true';
    primaryEl.addEventListener('change', () => {
      const isCustom = primaryEl.value === 'custom';
      if (primaryCustomGroup) primaryCustomGroup.style.display = isCustom ? 'block' : 'none';
      if (isCustom && primaryCustomInput) primaryCustomInput.focus();
    });
  }

  const moderateEl = document.getElementById('select-moderate-model');
  const moderateCustomGroup = document.getElementById('moderate-custom-model-group');
  const moderateCustomInput = document.getElementById('input-moderate-custom-model');
  if (moderateEl && !moderateEl.dataset.wiredCustomToggle) {
    moderateEl.dataset.wiredCustomToggle = 'true';
    moderateEl.addEventListener('change', () => {
      const isCustom = moderateEl.value === 'custom';
      if (moderateCustomGroup) moderateCustomGroup.style.display = isCustom ? 'block' : 'none';
      if (isCustom && moderateCustomInput) moderateCustomInput.focus();
    });
  }

  const heavyEl = document.getElementById('select-heavy-model');
  const heavyCustomGroup = document.getElementById('heavy-custom-model-group');
  const heavyCustomInput = document.getElementById('input-heavy-custom-model');
  if (heavyEl && !heavyEl.dataset.wiredCustomToggle) {
    heavyEl.dataset.wiredCustomToggle = 'true';
    heavyEl.addEventListener('change', () => {
      const isCustom = heavyEl.value === 'custom';
      if (heavyCustomGroup) heavyCustomGroup.style.display = isCustom ? 'block' : 'none';
      if (isCustom && heavyCustomInput) heavyCustomInput.focus();
    });
  }

  const modSlider = document.getElementById('slider-moderate-level');
  const modValBadge = document.getElementById('val-moderate-level');
  if (modSlider && !modSlider.dataset.wiredLevelSlider) {
    modSlider.dataset.wiredLevelSlider = 'true';
    const syncModLabel = () => {
      if (modValBadge) modValBadge.textContent = indexToLevelLabel(modSlider.value, 'Medium');
    };
    modSlider.addEventListener('input', syncModLabel);
    modSlider.addEventListener('change', syncModLabel);
  }

  const heavySlider = document.getElementById('slider-heavy-level');
  const heavyValBadge = document.getElementById('val-heavy-level');
  if (heavySlider && !heavySlider.dataset.wiredLevelSlider) {
    heavySlider.dataset.wiredLevelSlider = 'true';
    const syncHeavyLabel = () => {
      if (heavyValBadge) heavyValBadge.textContent = indexToLevelLabel(heavySlider.value, 'High');
    };
    heavySlider.addEventListener('input', syncHeavyLabel);
    heavySlider.addEventListener('change', syncHeavyLabel);
  }

  const ttrpgEl = document.getElementById('select-ttrpg-model');
  const ttrpgCustomGroup = document.getElementById('ttrpg-custom-model-group');
  const ttrpgCustomInput = document.getElementById('input-ttrpg-custom-model');
  const ttrpgSliderBox = document.getElementById('ttrpg-reasoning-slider-box');
  const ttrpgSlider = document.getElementById('slider-ttrpg-level');
  const ttrpgValBadge = document.getElementById('val-ttrpg-level');
  if (ttrpgEl && !ttrpgEl.dataset.wiredCustomToggle) {
    ttrpgEl.dataset.wiredCustomToggle = 'true';
    ttrpgEl.addEventListener('change', () => {
      const val = ttrpgEl.value;
      const isCustom = val === 'custom';
      const hideSlider = val === 'gemini-3.8-flash';
      if (ttrpgCustomGroup) ttrpgCustomGroup.style.display = isCustom ? 'block' : 'none';
      if (ttrpgSliderBox) ttrpgSliderBox.style.display = hideSlider ? 'none' : 'block';
      if (isCustom && ttrpgCustomInput) ttrpgCustomInput.focus();
    });
  }
  if (ttrpgSlider && !ttrpgSlider.dataset.wiredLevelSlider) {
    ttrpgSlider.dataset.wiredLevelSlider = 'true';
    const syncTtrpgLabel = () => {
      if (ttrpgValBadge) ttrpgValBadge.textContent = indexToLevelLabel(ttrpgSlider.value, 'Medium');
    };
    ttrpgSlider.addEventListener('input', syncTtrpgLabel);
    ttrpgSlider.addEventListener('change', syncTtrpgLabel);
  }

  // Image Generation Endpoint, Resolution Slider, Toggles & Caps
  const imgEl = document.getElementById('select-image-model');
  const imgCustomGroup = document.getElementById('image-custom-model-group');
  const imgCustomInput = document.getElementById('input-image-custom-model');
  const imgSlider = document.getElementById('slider-image-resolution');
  const imgValBadge = document.getElementById('val-image-resolution');
  const syncImgBadge = () => {
    if (!imgValBadge) return;
    const resKey = IMAGE_RESOLUTION_KEYS[parseInt(imgSlider ? imgSlider.value : '0', 10)] || '1K';
    const curModel = imgEl ? (imgEl.value === 'custom' ? (imgCustomInput?.value || '') : imgEl.value) : 'gemini-nano-banana-3';
    imgValBadge.textContent = formatImageResolutionBadge(resKey, curModel);
  };
  if (imgEl && !imgEl.dataset.wiredCustomToggle) {
    imgEl.dataset.wiredCustomToggle = 'true';
    imgEl.addEventListener('change', () => {
      const isCustom = imgEl.value === 'custom';
      if (imgCustomGroup) imgCustomGroup.style.display = isCustom ? 'block' : 'none';
      if (isCustom && imgCustomInput) imgCustomInput.focus();
      syncImgBadge();
    });
  }
  if (imgSlider && !imgSlider.dataset.wiredResSlider) {
    imgSlider.dataset.wiredResSlider = 'true';
    imgSlider.addEventListener('input', syncImgBadge);
    imgSlider.addEventListener('change', syncImgBadge);
  }
  const sChatEl = document.getElementById('toggle-settings-chat-images');
  if (sChatEl && !sChatEl.dataset.wiredImgSync) {
    sChatEl.dataset.wiredImgSync = 'true';
    sChatEl.addEventListener('change', () => {
      window.syncImageTogglePills(Boolean(sChatEl.checked), undefined);
    });
  }
  const sDocEl = document.getElementById('toggle-settings-doc-images');
  if (sDocEl && !sDocEl.dataset.wiredImgSync) {
    sDocEl.dataset.wiredImgSync = 'true';
    sDocEl.addEventListener('change', () => {
      window.syncImageTogglePills(undefined, Boolean(sDocEl.checked));
    });
  }
}

function syncTierEndpointsToUI(currentConfig) {
  currentConfig = currentConfig || {};
  const api = currentConfig.api || {};
  wireTierEndpointControls();

  // Tier 1 Primary
  const primaryEl = document.getElementById('select-primary-model') ||
                    document.getElementById('modelSelect') ||
                    document.querySelector('select[name="primary_model_endpoint"]');
  const primaryCustomGroup = document.getElementById('primary-custom-model-group');
  const primaryCustomInput = document.getElementById('input-primary-custom-model');
  const rawPrimary = String(
    currentConfig.primary_model_endpoint || api.model_id || currentConfig.tier1_fast_model || 'gemini-live-1'
  ).trim();
  if (primaryEl) {
    const presetOpts = [...primaryEl.options].map(o => o.value).filter(v => v !== 'custom');
    if (presetOpts.includes(rawPrimary)) {
      primaryEl.value = rawPrimary;
      if (primaryCustomGroup) primaryCustomGroup.style.display = 'none';
    } else {
      primaryEl.value = 'custom';
      if (primaryCustomGroup) primaryCustomGroup.style.display = 'block';
      if (primaryCustomInput) primaryCustomInput.value = rawPrimary !== 'custom' ? rawPrimary : '';
    }
  }

  // Tier 2 Moderate (Helium + Level Slider)
  const moderateEl = document.getElementById('select-moderate-model') ||
                     document.querySelector('select[name="tier2_moderate_model"]');
  const moderateCustomGroup = document.getElementById('moderate-custom-model-group');
  const moderateCustomInput = document.getElementById('input-moderate-custom-model');
  const modSlider = document.getElementById('slider-moderate-level');
  const modValBadge = document.getElementById('val-moderate-level');
  const rawModerate = currentConfig.tier2_moderate_model || api.moderate_model_id || 'gemini-helium:medium';
  const fallbackModLevel = currentConfig.tier2_moderate_level || api.tier2_moderate_level || 'medium';
  const parsedMod = splitEndpointProfile(rawModerate, 'gemini-helium', fallbackModLevel);
  if (moderateEl) {
    const presetModOpts = [...moderateEl.options].map(o => o.value).filter(v => v !== 'custom');
    if (presetModOpts.includes(parsedMod.base)) {
      moderateEl.value = parsedMod.base;
      if (moderateCustomGroup) moderateCustomGroup.style.display = 'none';
    } else {
      moderateEl.value = 'custom';
      if (moderateCustomGroup) moderateCustomGroup.style.display = 'block';
      if (moderateCustomInput) moderateCustomInput.value = parsedMod.base !== 'custom' ? parsedMod.base : '';
    }
  }
  const modIdx = levelKeyToIndex(parsedMod.level, 1);
  if (modSlider) modSlider.value = String(modIdx);
  if (modValBadge) modValBadge.textContent = indexToLevelLabel(modIdx, 'Medium');

  // Tier 3 Heavy (Neon / Carbon / Custom + Level Slider)
  const heavyEl = document.getElementById('select-heavy-model') ||
                  document.getElementById('proModelSelect') ||
                  document.querySelector('select[name="tier3_heavy_model"]') ||
                  document.querySelector('select[name="tier2_heavy_model"]');
  const heavyCustomGroup = document.getElementById('heavy-custom-model-group');
  const heavyCustomInput = document.getElementById('input-heavy-custom-model');
  const heavySlider = document.getElementById('slider-heavy-level');
  const heavyValBadge = document.getElementById('val-heavy-level');
  const rawHeavy = currentConfig.tier3_heavy_model || currentConfig.tier2_heavy_model || api.pro_model_id || 'gemini-4-neon:high';
  const fallbackHeavyLevel = currentConfig.tier3_thinking_level || currentConfig.tier2_thinking_level || api.tier3_thinking_level || api.tier2_thinking_level || 'high';
  const parsedHeavy = splitEndpointProfile(rawHeavy, 'gemini-4-neon', fallbackHeavyLevel);
  if (heavyEl) {
    const presetHeavyOpts = [...heavyEl.options].map(o => o.value).filter(v => v !== 'custom');
    if (presetHeavyOpts.includes(parsedHeavy.base)) {
      heavyEl.value = parsedHeavy.base;
      if (heavyCustomGroup) heavyCustomGroup.style.display = 'none';
    } else {
      heavyEl.value = 'custom';
      if (heavyCustomGroup) heavyCustomGroup.style.display = 'block';
      if (heavyCustomInput) heavyCustomInput.value = parsedHeavy.base !== 'custom' ? parsedHeavy.base : '';
    }
  }
  const heavyIdx = levelKeyToIndex(parsedHeavy.level, 2);
  if (heavySlider) heavySlider.value = String(heavyIdx);
  if (heavyValBadge) heavyValBadge.textContent = indexToLevelLabel(heavyIdx, 'High');

  // TTRPG Game Master Endpoint (Flash / Helium / Neon / Custom + Conditional Level Slider)
  const ttrpgEl = document.getElementById('select-ttrpg-model') ||
                  document.querySelector('select[name="ttrpg_model_endpoint"]');
  const ttrpgCustomGroup = document.getElementById('ttrpg-custom-model-group');
  const ttrpgCustomInput = document.getElementById('input-ttrpg-custom-model');
  const ttrpgSliderBox = document.getElementById('ttrpg-reasoning-slider-box');
  const ttrpgSlider = document.getElementById('slider-ttrpg-level');
  const ttrpgValBadge = document.getElementById('val-ttrpg-level');
  const rawTtrpg = currentConfig.ttrpg_model_endpoint || api.ttrpg_model_id || 'gemini-helium:medium';
  const fallbackTtrpgLevel = currentConfig.ttrpg_thinking_level || api.ttrpg_thinking_level || 'medium';
  const parsedTtrpg = splitEndpointProfile(rawTtrpg, 'gemini-helium', fallbackTtrpgLevel);
  if (ttrpgEl) {
    const presetTtrpgOpts = [...ttrpgEl.options].map(o => o.value).filter(v => v !== 'custom');
    if (presetTtrpgOpts.includes(parsedTtrpg.base)) {
      ttrpgEl.value = parsedTtrpg.base;
      if (ttrpgCustomGroup) ttrpgCustomGroup.style.display = 'none';
    } else {
      ttrpgEl.value = 'custom';
      if (ttrpgCustomGroup) ttrpgCustomGroup.style.display = 'block';
      if (ttrpgCustomInput) ttrpgCustomInput.value = parsedTtrpg.base !== 'custom' ? parsedTtrpg.base : '';
    }
    if (ttrpgSliderBox) {
      ttrpgSliderBox.style.display = (ttrpgEl.value === 'gemini-3.8-flash') ? 'none' : 'block';
    }
  }
  const ttrpgIdx = levelKeyToIndex(parsedTtrpg.level, 1);
  if (ttrpgSlider) ttrpgSlider.value = String(ttrpgIdx);
  if (ttrpgValBadge) ttrpgValBadge.textContent = indexToLevelLabel(ttrpgIdx, 'Medium');

  syncImageSettingsToUI(currentConfig);
}

function formatTierEndpoint(baseOrCustom, level, defaultBase, isCustom) {
  const raw = String(baseOrCustom || '').trim();
  if (!raw) {
    return `${defaultBase}:${level}`;
  }
  if (isCustom) {
    // Preserve explicit custom endpoint strings (e.g. "gemini-2.5-pro", "gemini-3.8-flash",
    // or explicit "gemini-4-neon:xhigh") without forcing a reasoning-level suffix on models
    // that do not use ":level" profiles.
    if (raw.includes(':')) {
      return raw;
    }
    const lower = raw.toLowerCase();
    if (lower.startsWith('gemini-4-') || lower.includes('helium')) {
      return `${raw}:${level}`;
    }
    return raw;
  }
  const cleanBase = (raw.split(':')[0] || '').trim() || defaultBase;
  if (cleanBase === 'gemini-3.8-flash') {
    return cleanBase;
  }
  return `${cleanBase}:${level}`;
}

function readTierEndpointsFromUI(fallbackConfig) {
  fallbackConfig = fallbackConfig || {};
  const api = fallbackConfig.api || {};

  // Tier 1 Primary
  const primaryEl = document.getElementById('select-primary-model') ||
                    document.getElementById('modelSelect') ||
                    document.querySelector('select[name="primary_model_endpoint"]');
  const primaryCustomInput = document.getElementById('input-primary-custom-model');
  let primaryModelVal = fallbackConfig.primary_model_endpoint || api.model_id || 'gemini-live-1';
  if (primaryEl) {
    if (primaryEl.value === 'custom') {
      const typed = (primaryCustomInput ? primaryCustomInput.value : '').trim();
      primaryModelVal = typed || 'gemini-live-1';
    } else if (primaryEl.value) {
      primaryModelVal = primaryEl.value;
    }
  }

  // Tier 2 Moderate
  const moderateEl = document.getElementById('select-moderate-model') ||
                     document.querySelector('select[name="tier2_moderate_model"]');
  const moderateCustomInput = document.getElementById('input-moderate-custom-model');
  const modSlider = document.getElementById('slider-moderate-level');
  let modLevel = modSlider
    ? indexToLevelKey(modSlider.value, 'medium')
    : (fallbackConfig.tier2_moderate_level || api.tier2_moderate_level || 'medium');
  let moderateModelVal;
  if (moderateEl) {
    if (moderateEl.value === 'custom') {
      const typedMod = (moderateCustomInput ? moderateCustomInput.value : '').trim();
      if (typedMod.includes(':')) {
        modLevel = splitEndpointProfile(typedMod, 'gemini-helium', modLevel).level;
      }
      moderateModelVal = formatTierEndpoint(typedMod, modLevel, 'gemini-helium', true);
    } else {
      moderateModelVal = formatTierEndpoint(moderateEl.value, modLevel, 'gemini-helium', false);
    }
  } else if (fallbackConfig.tier2_moderate_model) {
    const rawFallbackMod = String(fallbackConfig.tier2_moderate_model).trim();
    moderateModelVal = formatTierEndpoint(rawFallbackMod, modLevel, 'gemini-helium', true);
  } else {
    moderateModelVal = `gemini-helium:${modLevel}`;
  }

  // Tier 3 Heavy
  const heavyEl = document.getElementById('select-heavy-model') ||
                  document.getElementById('proModelSelect') ||
                  document.querySelector('select[name="tier3_heavy_model"]') ||
                  document.querySelector('select[name="tier2_heavy_model"]');
  const heavyCustomInput = document.getElementById('input-heavy-custom-model');
  const heavySlider = document.getElementById('slider-heavy-level');
  let heavyLevel = heavySlider
    ? indexToLevelKey(heavySlider.value, 'high')
    : (fallbackConfig.tier3_thinking_level || fallbackConfig.tier2_thinking_level || api.tier2_thinking_level || 'high');
  let heavyModelVal;
  if (heavyEl) {
    if (heavyEl.value === 'custom') {
      const typedHeavy = (heavyCustomInput ? heavyCustomInput.value : '').trim();
      if (typedHeavy.includes(':')) {
        heavyLevel = splitEndpointProfile(typedHeavy, 'gemini-4-neon', heavyLevel).level;
      }
      heavyModelVal = formatTierEndpoint(typedHeavy, heavyLevel, 'gemini-4-neon', true);
    } else {
      heavyModelVal = formatTierEndpoint(heavyEl.value, heavyLevel, 'gemini-4-neon', false);
    }
  } else if (fallbackConfig.tier3_heavy_model || fallbackConfig.tier2_heavy_model) {
    const rawFallbackHeavy = String(fallbackConfig.tier3_heavy_model || fallbackConfig.tier2_heavy_model).trim();
    heavyModelVal = formatTierEndpoint(rawFallbackHeavy, heavyLevel, 'gemini-4-neon', true);
  } else {
    heavyModelVal = `gemini-4-neon:${heavyLevel}`;
  }

  // TTRPG Game Master Endpoint
  const ttrpgEl = document.getElementById('select-ttrpg-model') ||
                  document.querySelector('select[name="ttrpg_model_endpoint"]');
  const ttrpgCustomInput = document.getElementById('input-ttrpg-custom-model');
  const ttrpgSlider = document.getElementById('slider-ttrpg-level');
  let ttrpgLevel = ttrpgSlider
    ? indexToLevelKey(ttrpgSlider.value, 'medium')
    : (fallbackConfig.ttrpg_thinking_level || api.ttrpg_thinking_level || 'medium');
  let ttrpgModelVal;
  if (ttrpgEl) {
    if (ttrpgEl.value === 'custom') {
      const typedTtrpg = (ttrpgCustomInput ? ttrpgCustomInput.value : '').trim();
      if (typedTtrpg.includes(':')) {
        ttrpgLevel = splitEndpointProfile(typedTtrpg, 'gemini-helium', ttrpgLevel).level;
      }
      ttrpgModelVal = formatTierEndpoint(typedTtrpg, ttrpgLevel, 'gemini-helium', true);
    } else {
      ttrpgModelVal = formatTierEndpoint(ttrpgEl.value, ttrpgLevel, 'gemini-helium', false);
    }
  } else if (fallbackConfig.ttrpg_model_endpoint) {
    const rawFallbackTtrpg = String(fallbackConfig.ttrpg_model_endpoint).trim();
    ttrpgModelVal = formatTierEndpoint(rawFallbackTtrpg, ttrpgLevel, 'gemini-helium', true);
  } else {
    ttrpgModelVal = `gemini-helium:${ttrpgLevel}`;
  }

  const imgSettings = readImageSettingsFromUI(fallbackConfig);

  return {
    primaryModelVal,
    moderateModelVal,
    modLevel,
    heavyModelVal,
    heavyLevel,
    ttrpgModelVal,
    ttrpgLevel,
    ...imgSettings
  };
}

// Gemini 4 Live is now the exclusive speech output engine
const STATIC_TTS_ENGINES = [
  { id: "gemini_live", display_name: "Gemini Live 1 Native Voice Stream" }
];

// Base fixed options for STT
const STATIC_STT_ENGINES = [
  { 
    id: "gemini_live_audio", 
    display_name: "Gemini Live Native Audio Stream (Real-Time Bidirectional - Recommended)" 
  },
  { 
    id: "gemini-3.5-transcribe", 
    display_name: "Gemini 3.5 Transcribe (Dedicated High-Speed STT)" 
  },
  { 
    id: "primary_flash_stt", 
    display_name: "Gemini Flash Multimodal Audio (REST One-Shot Fallback)" 
  }
];

function populateDropdown(el, items, currentValue) {
  if (!el) return;
  el.innerHTML = '';

  const list = Array.isArray(items) ? items : [];
  list.forEach(item => {
    const opt = document.createElement('option');
    opt.value = item.id;
    opt.textContent = item.display_name || item.label || item.id;
    if (item.id === currentValue) {
      opt.selected = true;
    }
    el.appendChild(opt);
  });

  // Keep active setting if not matched in list
  if (currentValue && ![...el.options].some(o => o.value === currentValue)) {
    const opt = new Option(`${currentValue} (Active)`, currentValue, true, true);
    el.prepend(opt);
  }
}

function populateFixedOptions(el, items) {
  if (!el) return;
  el.innerHTML = '';
  const list = Array.isArray(items) ? items : [];
  list.forEach(item => {
    const opt = document.createElement('option');
    opt.value = item.id;
    opt.textContent = item.display_name || item.label || item.id;
    el.appendChild(opt);
  });
}

function mergeDiscoveredModelOptions(defaultItems, discoveredItems, stripLevelSuffix = false) {
  const defaults = Array.isArray(defaultItems) ? defaultItems : [];
  const discovered = Array.isArray(discoveredItems) ? discoveredItems : [];
  const customOpt = defaults.find(i => i && i.id === 'custom') || { id: 'custom', display_name: 'Custom' };

  const seen = new Set();
  const baseList = [];
  defaults.forEach(item => {
    if (!item || !item.id || item.id === 'custom') return;
    if (!seen.has(item.id)) {
      seen.add(item.id);
      baseList.push(item);
    }
  });

  const extraList = [];
  discovered.forEach(raw => {
    const rawId = typeof raw === 'string' ? raw : (raw && raw.id ? String(raw.id) : '');
    const normalizedId = (stripLevelSuffix ? rawId.split(':')[0] : rawId).trim();
    if (!normalizedId || normalizedId === 'custom' || seen.has(normalizedId)) return;
    seen.add(normalizedId);
    const label = (typeof raw === 'object' && raw && (raw.display_name || raw.label))
      ? (stripLevelSuffix ? String(raw.display_name || raw.label).replace(/\s*\([^)]*(low|medium|high|extra|xhigh)[^)]*\)\s*/gi, '').trim() || normalizedId : (raw.display_name || raw.label))
      : normalizedId;
    extraList.push({ id: normalizedId, display_name: label });
  });

  const sortedExtras = sortModelsChronologically(extraList);
  return [...baseList, ...sortedExtras, customOpt];
}

function updateSettingsModelDropdowns(categorizedData, currentConfig) {
  currentConfig = currentConfig || {};
  categorizedData = categorizedData || {};

  // 1. Primary Model (Tier 1), Tier 2 Moderate Model (Helium), and Tier 3 Heavy Model (Neon / Carbon)
  const primaryEl = document.getElementById('select-primary-model') || 
                    document.getElementById('modelSelect') || 
                    document.querySelector('select[name="primary_model_endpoint"]');
  const moderateEl = document.getElementById('select-moderate-model') ||
                     document.querySelector('select[name="tier2_moderate_model"]');
  const heavyEl = document.getElementById('select-heavy-model') || 
                  document.getElementById('proModelSelect') || 
                  document.querySelector('select[name="tier3_heavy_model"]') ||
                  document.querySelector('select[name="tier2_heavy_model"]');
  const ttrpgEl = document.getElementById('select-ttrpg-model') ||
                  document.querySelector('select[name="ttrpg_model_endpoint"]');

  const discoveredPrimary = categorizedData.primary_models || categorizedData.primary_options || categorizedData.chat_models || categorizedData.tier1_options || [];
  const discoveredModerate = categorizedData.moderate_models || categorizedData.tier2_moderate_options || categorizedData.chat_models || [];
  const discoveredHeavy = categorizedData.heavy_models || categorizedData.tier3_options || categorizedData.tier2_options || [];
  const discoveredTtrpg = [
    ...(categorizedData.ttrpg_models || []),
    ...discoveredModerate,
    ...discoveredHeavy
  ];

  if (primaryEl) {
    populateFixedOptions(primaryEl, mergeDiscoveredModelOptions(DEFAULT_CHAT_MODELS, discoveredPrimary, false));
  }
  if (moderateEl) {
    populateFixedOptions(moderateEl, mergeDiscoveredModelOptions(DEFAULT_MODERATE_MODELS, discoveredModerate, true));
  }
  if (heavyEl) {
    populateFixedOptions(heavyEl, mergeDiscoveredModelOptions(DEFAULT_HEAVY_MODELS, discoveredHeavy, true));
  }
  if (ttrpgEl) {
    populateFixedOptions(ttrpgEl, mergeDiscoveredModelOptions(DEFAULT_TTRPG_MODELS, discoveredTtrpg, true));
  }
  syncTierEndpointsToUI(currentConfig);

  // 3. Speech to Text (STT) Dropdown (under Gemini API Key)
  const sttEl = document.getElementById('stt_endpoint') || 
                document.querySelector('select[name="stt_endpoint"]') ||
                document.getElementById('sttSelect') ||
                document.getElementById('select-stt-model');

  if (sttEl) {
    let rawStt = currentConfig.stt_endpoint || currentConfig.stt_model_endpoint || (currentConfig.api && (currentConfig.api.stt_model_id || currentConfig.api.stt_endpoint)) || 'gemini_live_audio';
    if (!['gemini_live_audio', 'gemini-3.5-transcribe', 'primary_flash_stt'].includes(rawStt)) {
      rawStt = 'gemini_live_audio';
    }
    populateDropdown(
      sttEl, 
      STATIC_STT_ENGINES, 
      rawStt
    );
  }
}

// Backwards compatibility aliases
const updateAllModelDropdowns = updateSettingsModelDropdowns;
const populateModelDropdowns = updateSettingsModelDropdowns;
const populateSelectOptions = populateDropdown;

// Voices Loading routine for Settings:
async function loadVoicesUI(config) {
  config = config || {};
  const voice = config.tts_voice || (config.api && config.api.voice_name) || 'Sulafat';

  if (window.solenethUI && typeof window.solenethUI.loadVoices === 'function') {
    await window.solenethUI.loadVoices('gemini_live', voice);
    return;
  }
  if (window.solenethUI && typeof window.solenethUI.setSelectedOutputVoice === 'function') {
    window.solenethUI.setSelectedOutputVoice(voice);
  }
}


// Audio Ducking UI Integration
async function loadAudioDuckingUI() {
  const toggle = document.getElementById('ducking-toggle');
  const listenToggle = document.getElementById('ducking-listening-toggle');
  const slider = document.getElementById('ducking-slider');
  const numInput = document.getElementById('ducking-input');
  const valDisplay = document.getElementById('ducking-val-display');
  const hintDisplay = document.getElementById('ducking-hint');
  const appNameInput = document.getElementById('ducking-app-name-input');
  const appVolInput = document.getElementById('ducking-app-vol-input');
  const addAppBtn = document.getElementById('ducking-add-app-btn');
  const scanAppsBtn = document.getElementById('ducking-scan-apps-btn');
  const restoreNowBtn = document.getElementById('ducking-restore-now-btn');
  const activeAppsBar = document.getElementById('ducking-active-apps-bar');
  const defaultsList = document.getElementById('ducking-app-defaults-list');
  const defaultsStatus = document.getElementById('ducking-defaults-status');

  let currentAppDefaults = {};

  function setDefaultsStatus(msg) {
    if (defaultsStatus) defaultsStatus.textContent = msg || '';
  }

  function syncDuckingUI(val) {
    if (slider) slider.value = val;
    if (numInput) numInput.value = val;
    if (valDisplay) valDisplay.textContent = `-${val}%`;
    if (hintDisplay) hintDisplay.textContent = `-${val}% background volume during speech. Dynamically lowers game and media audio while keeping Soleneth speech at 100%.`;
  }

  function renderAppDefaultsList(appDefaultsMap) {
    currentAppDefaults = { ...(appDefaultsMap || {}) };
    if (!defaultsList) return;
    const entries = Object.entries(currentAppDefaults).sort((a, b) => a[0].localeCompare(b[0]));
    if (entries.length === 0) {
      defaultsList.innerHTML = '<small class="description input-hint">No pinned app defaults configured (using automatic live pre-duck baselines).</small>';
      return;
    }
    defaultsList.innerHTML = '';
    for (const [procName, pct] of entries) {
      const row = document.createElement('div');
      row.style.cssText = 'display: flex; align-items: center; gap: 8px; padding: 4px 8px; border-radius: 6px; background: rgba(255,255,255,0.04);';

      const label = document.createElement('span');
      label.style.cssText = 'flex: 1; font-size: 0.84rem; font-family: monospace;';
      label.textContent = procName;

      const pctInput = document.createElement('input');
      pctInput.type = 'number';
      pctInput.min = '0';
      pctInput.max = '100';
      pctInput.step = '5';
      pctInput.value = String(pct);
      pctInput.className = 'hud-input';
      pctInput.style.cssText = 'width: 68px; text-align: center;';
      pctInput.title = `Default volume % for ${procName}`;
      pctInput.addEventListener('change', async () => {
        const clamped = Math.max(0, Math.min(100, parseInt(pctInput.value, 10) || 0));
        pctInput.value = String(clamped);
        if (window.pywebview && window.pywebview.api && window.pywebview.api.set_audio_ducking_app_default) {
          const res = await window.pywebview.api.set_audio_ducking_app_default(procName, clamped);
          if (res && res.app_defaults) {
            renderAppDefaultsList(res.app_defaults);
            setDefaultsStatus(`Pinned ${procName} default to ${clamped}%.`);
          }
        }
      });

      const pctSuffix = document.createElement('span');
      pctSuffix.style.cssText = 'font-size: 0.8rem; opacity: 0.75;';
      pctSuffix.textContent = '%';

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'btn-secondary-sm';
      removeBtn.textContent = '×';
      removeBtn.title = `Remove pinned default for ${procName}`;
      removeBtn.addEventListener('click', async () => {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.remove_audio_ducking_app_default) {
          const res = await window.pywebview.api.remove_audio_ducking_app_default(procName);
          if (res && res.app_defaults) {
            renderAppDefaultsList(res.app_defaults);
            setDefaultsStatus(`Removed pinned default for ${procName}.`);
          }
        }
      });

      row.appendChild(label);
      row.appendChild(pctInput);
      row.appendChild(pctSuffix);
      row.appendChild(removeBtn);
      defaultsList.appendChild(row);
    }
  }

  async function pinAppDefault(procName, volPct) {
    const cleanName = String(procName || '').trim().toLowerCase();
    if (!cleanName) {
      setDefaultsStatus('Enter an app process name (e.g. chrome.exe).');
      return;
    }
    const clamped = Math.max(0, Math.min(100, Number.isFinite(volPct) ? Math.round(volPct) : 100));
    if (window.pywebview && window.pywebview.api && window.pywebview.api.set_audio_ducking_app_default) {
      try {
        const res = await window.pywebview.api.set_audio_ducking_app_default(cleanName, clamped);
        if (res && res.status === 'success') {
          renderAppDefaultsList(res.app_defaults || {});
          setDefaultsStatus(`Pinned ${cleanName} default to ${clamped}%.`);
          if (appNameInput) appNameInput.value = '';
        } else if (res && res.error) {
          setDefaultsStatus(res.error);
        }
      } catch (err) {
        setDefaultsStatus(`Could not pin app default: ${err}`);
      }
    }
  }

  function saveDuckingSettings() {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.update_audio_ducking_settings) {
      const isEnabled = toggle ? toggle.checked : true;
      const pct = slider ? parseInt(slider.value, 10) : 60;
      const onListen = listenToggle ? listenToggle.checked : false;
      window.pywebview.api.update_audio_ducking_settings(isEnabled, pct, onListen);
      window.solenethUI?.showSettingsToast?.("✓ Audio ducking saved");
    }
  }

  if (slider && !slider.dataset.wiredDucking) {
    slider.dataset.wiredDucking = "1";
    slider.addEventListener('input', (e) => syncDuckingUI(e.target.value));
    slider.addEventListener('change', saveDuckingSettings);
  }

  if (numInput && !numInput.dataset.wiredDucking) {
    numInput.dataset.wiredDucking = "1";
    numInput.addEventListener('input', (e) => syncDuckingUI(e.target.value));
    numInput.addEventListener('change', (e) => {
      syncDuckingUI(e.target.value);
      saveDuckingSettings();
    });
  }

  if (toggle && !toggle.dataset.wiredDucking) {
    toggle.dataset.wiredDucking = "1";
    toggle.addEventListener('change', saveDuckingSettings);
  }

  if (listenToggle && !listenToggle.dataset.wiredDucking) {
    listenToggle.dataset.wiredDucking = "1";
    listenToggle.addEventListener('change', saveDuckingSettings);
  }

  if (addAppBtn && !addAppBtn.dataset.wiredDucking) {
    addAppBtn.dataset.wiredDucking = "1";
    addAppBtn.addEventListener('click', () => {
      const nameVal = appNameInput ? appNameInput.value : '';
      const volVal = appVolInput ? parseInt(appVolInput.value, 10) : 100;
      pinAppDefault(nameVal, volVal);
    });
  }

  if (scanAppsBtn && !scanAppsBtn.dataset.wiredDucking) {
    scanAppsBtn.dataset.wiredDucking = "1";
    scanAppsBtn.addEventListener('click', async () => {
      if (!(window.pywebview && window.pywebview.api && window.pywebview.api.get_active_audio_sessions)) return;
      try {
        setDefaultsStatus('Scanning active Windows audio sessions...');
        const res = await window.pywebview.api.get_active_audio_sessions();
        const apps = (res && Array.isArray(res.apps)) ? res.apps : [];
        if (activeAppsBar) {
          activeAppsBar.innerHTML = '';
          if (apps.length === 0) {
            activeAppsBar.style.display = 'none';
            setDefaultsStatus('No other active audio sessions detected right now.');
            return;
          }
          activeAppsBar.style.display = 'flex';
          for (const app of apps) {
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'btn-secondary-sm';
            chip.title = `Click to pin ${app.proc_name} at its current ${app.current_volume_pct}% volume (${app.device_name || 'Audio Device'})`;
            chip.textContent = `+ ${app.proc_name} (${app.current_volume_pct}%)`;
            chip.addEventListener('click', () => pinAppDefault(app.proc_name, app.current_volume_pct));
            activeAppsBar.appendChild(chip);
          }
          setDefaultsStatus(`Found ${apps.length} active audio app(s). Click any app to pin its current volume as default.`);
        }
      } catch (err) {
        setDefaultsStatus(`Scan failed: ${err}`);
      }
    });
  }

  if (restoreNowBtn && !restoreNowBtn.dataset.wiredDucking) {
    restoreNowBtn.dataset.wiredDucking = "1";
    restoreNowBtn.addEventListener('click', async () => {
      if (!(window.pywebview && window.pywebview.api && window.pywebview.api.restore_audio_ducking_defaults)) return;
      try {
        const res = await window.pywebview.api.restore_audio_ducking_defaults();
        if (res && res.status === 'success') {
          setDefaultsStatus(`Restored audio sessions (${res.updated || 0} updated).`);
        } else {
          setDefaultsStatus((res && res.error) || 'Restore failed.');
        }
      } catch (err) {
        setDefaultsStatus(`Restore failed: ${err}`);
      }
    });
  }

  if (typeof window !== "undefined" && window.pywebview && window.pywebview.api && window.pywebview.api.get_audio_ducking_settings) {
    try {
      const cfg = await window.pywebview.api.get_audio_ducking_settings();
      if (cfg) {
        if (toggle && cfg.enabled !== undefined) {
          toggle.checked = Boolean(cfg.enabled);
        }
        if (listenToggle && cfg.duck_on_listening !== undefined) {
          listenToggle.checked = Boolean(cfg.duck_on_listening);
        }
        if (cfg.duck_percentage !== undefined) {
          syncDuckingUI(cfg.duck_percentage);
        }
        renderAppDefaultsList(cfg.app_defaults || {});
      }
    } catch (e) {
      console.warn("Could not load audio ducking settings:", e);
    }
  }
}

// Initialization routine inside Settings load:
async function loadSettingsUI() {
  let config = {};
  if (typeof window !== "undefined" && window.pywebview && window.pywebview.api) {
    try {
      if (window.pywebview.api.get_config) {
        config = await window.pywebview.api.get_config();
      }
    } catch (err) {
      console.warn("Could not load settings UI via pywebview api:", err);
    }
  }
  loadStartupSettings(config);
  updateSettingsModelDropdowns({}, config);
  await loadVoicesUI(config);
  await loadOAuthStatusUI();
  await loadAudioDuckingUI();
  await loadCompanionDeckSettings();
  await loadDriveSyncStatus();
  await loadVrPresetsUI();
}

function showOAuthFeedback(msg, isError = false) {
  const banner = document.getElementById('oauthFeedbackBanner');
  if (!banner) return;
  banner.style.display = msg ? 'block' : 'none';
  banner.style.color = isError ? 'var(--accent-rose)' : 'var(--accent-cyan)';
  banner.textContent = msg || '';
}

function renderOAuthStatus(statusMap) {
  if (!statusMap || typeof statusMap !== 'object') return;
  const hasKey = (k) => Object.prototype.hasOwnProperty.call(statusMap, k) && statusMap[k] !== undefined;

  const updateProviderRow = (provKey, prefix) => {
    const info = statusMap[provKey] || {};
    const connected = Boolean(info.connected);
    const badge = document.getElementById(`oauth${prefix}StatusBadge`);
    const label = document.getElementById(`oauth${prefix}AccountLabel`);
    const disBtn = document.getElementById(`btnDisconnect${prefix === 'Imap' ? 'Imap' : prefix + 'OAuth'}`);

    if (badge) {
      badge.textContent = connected ? 'CONNECTED' : 'DISCONNECTED';
      badge.className = `step-status-pill ${connected ? 'done' : 'pending'}`;
    }
    if (label) {
      if (connected) {
        const acct = info.account_email || info.account_name || 'Connected Account';
        label.textContent = `Connected as ${acct}`;
        label.style.color = 'var(--accent-emerald)';
      } else {
        label.textContent = 'Not connected';
        label.style.color = 'var(--text-muted)';
      }
    }
    if (disBtn) {
      disBtn.style.display = connected ? 'inline-block' : 'none';
    }
  };

  if (hasKey('google')) {
    updateProviderRow('google', 'Google');
    const gInfo = statusMap.google || {};
    const gCidInput = document.getElementById('oauthGoogleClientId');
    if (gCidInput && gInfo.client_id && !gCidInput.value) {
      gCidInput.value = gInfo.client_id;
    }
  }

  if (hasKey('microsoft')) {
    updateProviderRow('microsoft', 'Microsoft');
    const mInfo = statusMap.microsoft || {};
    const mCidInput = document.getElementById('oauthMicrosoftClientId');
    if (mCidInput && mInfo.client_id && !mCidInput.value) {
      mCidInput.value = mInfo.client_id;
    }
    const mTenantInput = document.getElementById('oauthMicrosoftTenantId');
    if (mTenantInput && mInfo.tenant_id) {
      mTenantInput.value = mInfo.tenant_id;
    }
  }

  if (hasKey('imap')) {
    updateProviderRow('imap', 'Imap');
    const iInfo = statusMap.imap || {};
    const iEmail = document.getElementById('oauthImapEmail');
    const iHost = document.getElementById('oauthImapHost');
    const sHost = document.getElementById('oauthSmtpHost');
    if (iEmail && iInfo.account_email && !iEmail.value) iEmail.value = iInfo.account_email;
    if (iHost && iInfo.imap_host && !iHost.value) iHost.value = iInfo.imap_host;
    if (sHost && iInfo.smtp_host && !sHost.value) sHost.value = iInfo.smtp_host;
  }

  // Steam (Gaming & Presence) Status
  if (hasKey('steam')) {
    const steamInfo = statusMap.steam || {};
    const steamConnected = Boolean(steamInfo.connected);
    const steamBadge = document.getElementById('oauthSteamStatusBadge');
    const steamLabel = document.getElementById('oauthSteamAccountLabel');
    const steamConnectBtn = document.getElementById('btnConnectSteam');
    const steamDisconnectBtn = document.getElementById('btnDisconnectSteam');
    const steamKeyInput = document.getElementById('steamApiKeyInput');
    const steamIdInput = document.getElementById('steamId64Input');
    const steamAutoDetect = document.getElementById('steamAutoDetectAppId');

    if (steamBadge) {
      steamBadge.textContent = steamConnected ? 'CONNECTED' : 'DISCONNECTED';
      steamBadge.className = `step-status-pill ${steamConnected ? 'done' : 'pending'}`;
    }
    if (steamLabel) {
      if (steamConnected) {
        const name = steamInfo.persona_name
          ? `${steamInfo.persona_name} (SteamID: ${steamInfo.steam_id64 || ''})`
          : (steamInfo.steam_id64 ? `SteamID: ${steamInfo.steam_id64}` : 'Connected Account');
        steamLabel.textContent = `Connected as ${name}`;
        steamLabel.style.color = 'var(--accent-emerald)';
      } else {
        steamLabel.textContent = 'Not connected';
        steamLabel.style.color = 'var(--text-muted)';
      }
    }
    if (steamConnectBtn) {
      steamConnectBtn.textContent = steamConnected ? 'Configure Steam' : 'Sign into Steam';
    }
    if (steamDisconnectBtn) {
      steamDisconnectBtn.style.display = steamConnected ? 'inline-block' : 'none';
    }
    if (steamKeyInput && steamInfo.has_api_key && (!steamKeyInput.value || steamKeyInput.value === '••••••••')) {
      steamKeyInput.value = steamInfo.api_key_masked || '••••••••';
    }
    if (steamIdInput && steamInfo.steam_id64 && !steamIdInput.value) {
      steamIdInput.value = steamInfo.steam_id64;
    }
    if (steamAutoDetect && steamInfo.auto_detect_active_appid !== undefined) {
      steamAutoDetect.checked = Boolean(steamInfo.auto_detect_active_appid);
    }

    const pollRadio = document.getElementById('steamFriendPollRadio');
    const pollInterval = document.getElementById('steamFriendPollInterval');
    if (pollRadio) {
      pollRadio.checked = Boolean(steamInfo.poll_friends_status);
      pollRadio.disabled = !steamConnected;
    }
    if (pollInterval) {
      if (steamInfo.poll_interval_minutes) {
        pollInterval.value = String(steamInfo.poll_interval_minutes);
      }
      pollInterval.disabled = !steamConnected;
    }
  }

  // Background Email Monitoring Status
  if (hasKey('email_monitoring')) {
    const emailMonInfo = statusMap.email_monitoring || {};
    const emailMonBadge = document.getElementById('emailMonitorStatusBadge');
    const chkEmailMonEn = document.getElementById('chkEmailMonitorEnabled');
    const chkEmailMonVerb = document.getElementById('chkEmailMonitorVerbal');
    const emailMonPoll = document.getElementById('emailMonitorPollInterval');
    if (emailMonBadge && emailMonInfo.enabled !== undefined) {
      if (emailMonInfo.enabled) {
        emailMonBadge.textContent = emailMonInfo.running ? 'MONITORING' : 'ACTIVE';
        emailMonBadge.className = 'step-status-pill done';
      } else {
        emailMonBadge.textContent = 'DISABLED';
        emailMonBadge.className = 'step-status-pill pending';
      }
    }
    if (chkEmailMonEn && emailMonInfo.enabled !== undefined) {
      chkEmailMonEn.checked = Boolean(emailMonInfo.enabled);
    }
    if (chkEmailMonVerb && emailMonInfo.verbal_announcement !== undefined) {
      chkEmailMonVerb.checked = Boolean(emailMonInfo.verbal_announcement);
    }
    if (emailMonPoll && emailMonInfo.poll_interval_seconds !== undefined) {
      emailMonPoll.value = String(emailMonInfo.poll_interval_seconds);
    }
  }

  // Desktop Notifications Status (Discord, Slack, Teams, etc.)
  if (hasKey('desktop_notifications')) {
    const notifInfo = statusMap.desktop_notifications || {};
    const notifBadge = document.getElementById('discordNotifStatusBadge');
    const notifLabel = document.getElementById('discordNotifStatusLabel');
    const notifEnabledChk = document.getElementById('chkDiscordNotifEnabled');
    const notifVerbalChk = document.getElementById('chkDiscordNotifVerbal');
    const notifPollInterval = document.getElementById('discordNotifPollInterval');
    const notifTargetApps = document.getElementById('discordNotifTargetAppsInput');

    if (notifBadge && notifInfo.enabled !== undefined) {
      if (!notifInfo.supported) {
        notifBadge.textContent = 'UNAVAILABLE';
        notifBadge.className = 'step-status-pill pending';
      } else if (notifInfo.enabled) {
        notifBadge.textContent = notifInfo.running ? 'LISTENING' : 'ACTIVE';
        notifBadge.className = 'step-status-pill done';
      } else {
        notifBadge.textContent = 'DISABLED';
        notifBadge.className = 'step-status-pill pending';
      }
    }
    if (notifLabel && notifInfo.status_label) {
      notifLabel.textContent = notifInfo.status_label;
      notifLabel.style.color = (notifInfo.enabled && notifInfo.supported) ? 'var(--accent-cyan)' : 'var(--text-muted)';
    }
    if (notifEnabledChk && notifInfo.enabled !== undefined) {
      notifEnabledChk.checked = Boolean(notifInfo.enabled);
    }
    if (notifVerbalChk && notifInfo.verbal_announcement !== undefined) {
      notifVerbalChk.checked = Boolean(notifInfo.verbal_announcement);
    }
    if (notifPollInterval && notifInfo.poll_interval_seconds !== undefined) {
      notifPollInterval.value = String(notifInfo.poll_interval_seconds);
    }
    if (notifTargetApps && Array.isArray(notifInfo.target_apps) && notifInfo.target_apps.length > 0) {
      notifTargetApps.value = notifInfo.target_apps.join(', ');
    }

    const notifIncludeWl = document.getElementById('chkDiscordIncludeWhitelist');
    const notifIncludeWlDrawer = document.getElementById('chkDiscordIncludeWhitelistDrawer');
    if (notifInfo.include_whitelist_apps !== undefined) {
      if (notifIncludeWl) notifIncludeWl.checked = Boolean(notifInfo.include_whitelist_apps);
      if (notifIncludeWlDrawer) notifIncludeWlDrawer.checked = Boolean(notifInfo.include_whitelist_apps);
    }

    const wlBadgeList = document.getElementById('discordWhitelistBadgeList');
    if (wlBadgeList && Array.isArray(notifInfo.whitelist_apps)) {
      const apps = notifInfo.whitelist_apps;
      if (!apps.length) {
        wlBadgeList.innerHTML = '<span style="color: var(--text-muted); font-size: 0.75rem; font-style: italic;">No programs added to whitelist yet.</span>';
      } else {
        wlBadgeList.innerHTML = apps.map(app => `
          <span style="display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 4px; background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.25); color: var(--accent-cyan); font-size: 0.74rem;">
            🛡️ ${escapeSettingsHtml(app)}
          </span>
        `).join('');
      }
    }
  }

  // Live Streaming & Broadcaster Watchlist Status
  if (hasKey('streaming') || hasKey('twitch')) {
    const streamInfo = statusMap.streaming || {};
    const twOAuthPill = document.getElementById('twitchOAuthStatusPill');
    const twConnectBtn = document.getElementById('btnConnectTwitchOAuth');
    const twDisconnectBtn = document.getElementById('btnDisconnectTwitchOAuth');
    const twConnected = streamInfo.twitch_oauth_connected || (statusMap.twitch && statusMap.twitch.connected);
    const twUser = streamInfo.twitch_account_name || (statusMap.twitch && statusMap.twitch.account_name) || '';

    if (twOAuthPill) {
      if (twConnected) {
        twOAuthPill.textContent = twUser ? `CONNECTED (${twUser})` : 'CONNECTED';
        twOAuthPill.className = 'step-status-pill done';
        if (twConnectBtn) twConnectBtn.style.display = 'none';
        if (twDisconnectBtn) twDisconnectBtn.style.display = 'inline-block';
      } else {
        twOAuthPill.textContent = 'DISCONNECTED';
        twOAuthPill.className = 'step-status-pill pending';
        if (twConnectBtn) twConnectBtn.style.display = 'inline-block';
        if (twDisconnectBtn) twDisconnectBtn.style.display = 'none';
      }
    }
  }

  if (hasKey('streaming')) {
    const streamInfo = statusMap.streaming || {};
    const streamBadge = document.getElementById('streamingStatusBadge');
    const streamLabel = document.getElementById('streamingStatusLabel');
    const streamEnabledChk = document.getElementById('chkStreamingEnabled');
    const streamVerbalChk = document.getElementById('chkStreamingVerbal');
    const streamPollInterval = document.getElementById('streamingPollInterval');
    const twIdInput = document.getElementById('twitchClientIdInput');
    const twSecInput = document.getElementById('twitchClientSecretInput');
    const ytKeyInput = document.getElementById('youtubeApiKeyInput');
    const chipsList = document.getElementById('streamingChipsList');
    const countBadge = document.getElementById('streamingWatchlistCount');

    if (streamBadge && streamInfo.enabled !== undefined) {
      if (streamInfo.enabled) {
        streamBadge.textContent = streamInfo.running ? 'LISTENING' : 'ACTIVE';
        streamBadge.className = 'step-status-pill done';
      } else {
        streamBadge.textContent = 'DISABLED';
        streamBadge.className = 'step-status-pill pending';
      }
    }

    const twChannels = streamInfo.twitch_channels || [];
    const ytChannels = streamInfo.youtube_channels || [];
    const totalChannels = twChannels.length + ytChannels.length;

    if (streamLabel) {
      const parts = [];
      if (streamInfo.twitch_connected) parts.push('Twitch (Connected)');
      else parts.push('Twitch');
      if (streamInfo.youtube_connected) parts.push('YouTube (Connected)');
      else parts.push('YouTube');
      streamLabel.textContent = `Monitoring ${totalChannels} creators across ${parts.join(' & ')}`;
      streamLabel.style.color = streamInfo.enabled ? 'var(--accent-cyan)' : 'var(--text-muted)';
    }

    if (countBadge) {
      countBadge.textContent = `${totalChannels} CHANNEL${totalChannels === 1 ? '' : 'S'}`;
    }

    if (streamEnabledChk && streamInfo.enabled !== undefined) {
      streamEnabledChk.checked = Boolean(streamInfo.enabled);
    }
    if (streamVerbalChk && streamInfo.verbal_alerts !== undefined) {
      streamVerbalChk.checked = Boolean(streamInfo.verbal_alerts);
    }
    if (streamPollInterval && streamInfo.poll_interval_seconds !== undefined) {
      streamPollInterval.value = String(streamInfo.poll_interval_seconds);
    }

    if (twIdInput && streamInfo.has_twitch_id && (!twIdInput.value || twIdInput.value === '••••••••')) {
      twIdInput.value = streamInfo.twitch_client_id_masked || '••••••••';
    }
    if (twSecInput && streamInfo.has_twitch_secret && (!twSecInput.value || twSecInput.value === '••••••••')) {
      twSecInput.value = '••••••••';
    }
    if (ytKeyInput && streamInfo.has_youtube_key && (!ytKeyInput.value || ytKeyInput.value === '••••••••')) {
      ytKeyInput.value = streamInfo.youtube_api_key_masked || '••••••••';
    }

    // Update YouTube OAuth Pill & Button
    const ytOAuthPill = document.getElementById('youtubeOAuthStatusPill');
    const ytConnectBtn = document.getElementById('btnConnectYouTubeOAuth');
    const ytDisconnectBtn = document.getElementById('btnDisconnectYouTubeOAuth');
    const ytOauthConnected = streamInfo.youtube_oauth_connected || (statusMap.google && statusMap.google.connected && (statusMap.google.scopes || []).some(s => s.includes('youtube')));

    if (ytOAuthPill) {
      if (ytOauthConnected) {
        ytOAuthPill.textContent = 'GOOGLE LINKED';
        ytOAuthPill.className = 'step-status-pill done';
        if (ytConnectBtn) ytConnectBtn.style.display = 'none';
        if (ytDisconnectBtn) ytDisconnectBtn.style.display = 'inline-block';
      } else if (streamInfo.youtube_connected) {
        ytOAuthPill.textContent = 'API KEY ACTIVE';
        ytOAuthPill.className = 'step-status-pill done';
        if (ytConnectBtn) ytConnectBtn.style.display = 'inline-block';
        if (ytDisconnectBtn) ytDisconnectBtn.style.display = 'none';
      } else {
        ytOAuthPill.textContent = 'DISCONNECTED';
        ytOAuthPill.className = 'step-status-pill pending';
        if (ytConnectBtn) ytConnectBtn.style.display = 'inline-block';
        if (ytDisconnectBtn) ytDisconnectBtn.style.display = 'none';
      }
    }

    // Render Creator Chips
    if (chipsList) {
      const esc = (t) => {
        const d = document.createElement('div');
        d.innerText = String(t || '');
        return d.innerHTML;
      };

      if (!totalChannels) {
        chipsList.innerHTML = '<span style="color: var(--text-muted); font-size: 0.8rem; font-style: italic;">No creators monitored yet. Add a username above or ask Soleneth via voice.</span>';
      } else {
        const twHtml = twChannels.map(ch => `
          <span style="display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 6px; background: rgba(168, 85, 247, 0.15); border: 1px solid rgba(168, 85, 247, 0.35); color: var(--accent-violet); font-size: 0.8rem;">
            <span style="font-weight: 700; font-size: 0.68rem; background: #9333ea; color: #fff; padding: 1px 5px; border-radius: 3px;">TWITCH</span>
            <strong>${esc(ch)}</strong>
            <span class="remove-stream-chip" data-platform="twitch" data-channel="${esc(ch)}" style="cursor: pointer; opacity: 0.7; font-weight: bold; margin-left: 4px; font-size: 0.85rem;" title="Remove ${esc(ch)}">✕</span>
          </span>
        `).join('');

        const ytHtml = ytChannels.map(entry => {
          const name = typeof entry === 'object' ? (entry.name || entry.channel_id) : entry;
          const cid = typeof entry === 'object' ? entry.channel_id : entry;
          return `
            <span style="display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 6px; background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.35); color: var(--accent-rose); font-size: 0.8rem;">
              <span style="font-weight: 700; font-size: 0.68rem; background: #dc2626; color: #fff; padding: 1px 5px; border-radius: 3px;">YOUTUBE</span>
              <strong>${esc(name)}</strong>
              <span class="remove-stream-chip" data-platform="youtube" data-channel="${esc(cid)}" style="cursor: pointer; opacity: 0.7; font-weight: bold; margin-left: 4px; font-size: 0.85rem;" title="Remove ${esc(name)}">✕</span>
            </span>
          `;
        }).join('');

        chipsList.innerHTML = twHtml + ytHtml;

        chipsList.querySelectorAll('.remove-stream-chip').forEach(el => {
          el.addEventListener('click', async (e) => {
            e.stopPropagation();
            const plat = el.dataset.platform;
            const chan = el.dataset.channel;
            if (!window.pywebview?.api?.remove_stream_channel) return;
            try {
              const res = await window.pywebview.api.remove_stream_channel(plat, chan);
              if (res && res.status) {
                renderOAuthStatus({ streaming: res.status });
                const banner = document.getElementById('streamingFeedbackBanner');
                if (banner) {
                  banner.style.display = 'block';
                  banner.style.color = 'var(--accent-cyan)';
                  banner.textContent = `Removed ${chan} from ${plat} watchlist.`;
                  setTimeout(() => { banner.style.display = 'none'; }, 3500);
                }
              }
            } catch (err) {
              console.error('Failed removing stream channel:', err);
            }
          });
        });
      }
    }
  }

  // Render Instant Replay Capture Status
  const rInfo = statusMap.replay_capture;
  if (rInfo) {
    const chk = document.getElementById('chkReplayCaptureEnabled');
    if (chk && rInfo.enabled !== undefined) chk.checked = Boolean(rInfo.enabled);
    const sel = document.getElementById('selReplayCaptureBackend');
    if (sel && rInfo.backend) sel.value = rInfo.backend;
    const txtCue = document.getElementById('txtReplaySpokenConfirmation');
    if (txtCue && rInfo.spoken_confirmation) txtCue.value = rInfo.spoken_confirmation;
    const obsDrawer = document.getElementById('replayObsConfigDrawer');
    if (obsDrawer) obsDrawer.style.display = rInfo.backend === 'obs_websocket' ? 'block' : 'none';
    const badge = document.getElementById('replayCaptureStatusBadge');
    if (badge) {
      badge.textContent = rInfo.enabled ? 'ENABLED' : 'DISABLED';
      badge.className = `step-status-pill ${rInfo.enabled ? 'done' : 'pending'}`;
    }
    const lbl = document.getElementById('replayCaptureBackendLabel');
    if (lbl) {
      if (rInfo.backend === 'shadowplay') lbl.textContent = 'NVIDIA ShadowPlay (Alt + F10)';
      else if (rInfo.backend === 'xbox_game_bar') lbl.textContent = 'Xbox Game Bar (Win + Alt + G)';
      else if (rInfo.backend === 'obs_websocket') lbl.textContent = `OBS Studio WebSocket (${rInfo.obs?.host || 'localhost'}:${rInfo.obs?.port || 4455})`;
    }
    if (rInfo.obs) {
      const h = document.getElementById('txtReplayObsHost');
      if (h && rInfo.obs.host) h.value = rInfo.obs.host;
      const p = document.getElementById('numReplayObsPort');
      if (p && rInfo.obs.port) p.value = rInfo.obs.port;
    }
  }
}

async function loadOAuthStatusUI() {
  if (typeof window !== 'undefined' && window.pywebview && window.pywebview.api && window.pywebview.api.get_oauth_status) {
    try {
      const status = await window.pywebview.api.get_oauth_status();
      renderOAuthStatus(status);
    } catch (e) {
      console.warn('Could not load OAuth status:', e);
    }
  }
}

function wireOAuthAccountButtons() {
  const bindOnce = (id, handler) => {
    const el = document.getElementById(id);
    if (!el || el.dataset.wiredOAuth === 'true') return;
    el.dataset.wiredOAuth = 'true';
    el.addEventListener('click', handler);
  };

  bindOnce('btnSaveGoogleOAuth', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const cid = (document.getElementById('oauthGoogleClientId')?.value || '').trim();
    const sec = (document.getElementById('oauthGoogleClientSecret')?.value || '').trim();
    const payload = { client_id: cid };
    if (sec) payload.client_secret = sec;
    const res = await window.pywebview.api.save_oauth_client_config('google', payload);
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showOAuthFeedback('Google OAuth Client ID saved to DPAPI vault.');
    } else {
      showOAuthFeedback(res?.error || 'Failed saving Google Client ID.', true);
    }
  });

  bindOnce('btnConnectGoogleOAuth', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const cid = (document.getElementById('oauthGoogleClientId')?.value || '').trim();
    const sec = (document.getElementById('oauthGoogleClientSecret')?.value || '').trim();
    if (cid) {
      const payload = { client_id: cid };
      if (sec) payload.client_secret = sec;
      await window.pywebview.api.save_oauth_client_config('google', payload);
    }
    const res = await window.pywebview.api.start_oauth_flow('google');
    if (res && res.success) {
      showOAuthFeedback(res.message || 'Complete Google sign-in in your browser...');
    } else {
      const drawer = document.getElementById('oauthDeveloperSetupDrawer');
      if (drawer && (res?.error || '').toLowerCase().includes('client id')) {
        drawer.open = true;
        document.getElementById('oauthGoogleClientId')?.focus();
      }
      showOAuthFeedback(res?.error || 'Could not start Google OAuth flow.', true);
    }
  });

  bindOnce('btnDisconnectGoogleOAuth', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const res = await window.pywebview.api.disconnect_oauth_provider('google');
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showOAuthFeedback('Disconnected Google account.');
    }
  });

  bindOnce('btnSaveMicrosoftOAuth', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const cid = (document.getElementById('oauthMicrosoftClientId')?.value || '').trim();
    const tenant = (document.getElementById('oauthMicrosoftTenantId')?.value || 'common').trim() || 'common';
    const res = await window.pywebview.api.save_oauth_client_config('microsoft', { client_id: cid, tenant_id: tenant });
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showOAuthFeedback('Microsoft Application Client ID saved to DPAPI vault.');
    } else {
      showOAuthFeedback(res?.error || 'Failed saving Microsoft Client ID.', true);
    }
  });

  bindOnce('btnConnectMicrosoftOAuth', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const cid = (document.getElementById('oauthMicrosoftClientId')?.value || '').trim();
    const tenant = (document.getElementById('oauthMicrosoftTenantId')?.value || 'common').trim() || 'common';
    if (cid) {
      await window.pywebview.api.save_oauth_client_config('microsoft', { client_id: cid, tenant_id: tenant });
    }
    const res = await window.pywebview.api.start_oauth_flow('microsoft');
    if (res && res.success) {
      showOAuthFeedback(res.message || 'Complete Microsoft sign-in in your browser...');
    } else {
      const drawer = document.getElementById('oauthDeveloperSetupDrawer');
      if (drawer && (res?.error || '').toLowerCase().includes('client id')) {
        drawer.open = true;
        document.getElementById('oauthMicrosoftClientId')?.focus();
      }
      showOAuthFeedback(res?.error || 'Could not start Microsoft OAuth flow.', true);
    }
  });

  bindOnce('btnDisconnectMicrosoftOAuth', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const res = await window.pywebview.api.disconnect_oauth_provider('microsoft');
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showOAuthFeedback('Disconnected Microsoft account.');
    }
  });

  bindOnce('btnConnectImap', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const email_address = (document.getElementById('oauthImapEmail')?.value || '').trim();
    const app_password = (document.getElementById('oauthImapPassword')?.value || '').trim();
    const imap_host = (document.getElementById('oauthImapHost')?.value || '').trim();
    const smtp_host = (document.getElementById('oauthSmtpHost')?.value || '').trim();
    showOAuthFeedback('Verifying IMAP connection...');
    const res = await window.pywebview.api.save_oauth_client_config('imap', {
      email_address,
      app_password,
      imap_host,
      smtp_host,
    });
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showOAuthFeedback(`Connected IMAP account (${email_address}).`);
    } else {
      showOAuthFeedback(res?.error || 'IMAP connection failed.', true);
    }
  });

  bindOnce('btnDisconnectImap', async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    const res = await window.pywebview.api.disconnect_oauth_provider('imap');
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showOAuthFeedback('Disconnected IMAP account.');
    }
  });

  // Steam (Gaming & Presence) Event Handlers
  const showSteamFeedback = (msg, isErr = false) => {
    const el = document.getElementById('steamFeedbackBanner');
    if (!el) return;
    el.style.display = 'block';
    el.style.color = isErr ? 'var(--accent-rose)' : 'var(--accent-cyan)';
    el.textContent = msg;
    setTimeout(() => { if (el) el.style.display = 'none'; }, 6000);
  };

  bindOnce('btnConnectSteam', () => {
    const drawer = document.getElementById('steamConfigDrawer');
    if (!drawer) return;
    const isClosed = drawer.style.display === 'none' || !drawer.style.display;
    drawer.style.display = isClosed ? 'block' : 'none';
    if (isClosed) {
      const keyInput = document.getElementById('steamApiKeyInput');
      if (keyInput && (!keyInput.value || keyInput.value.includes('•'))) {
        keyInput.focus();
      }
    }
  });

  bindOnce('btnCancelSteamConfig', () => {
    const drawer = document.getElementById('steamConfigDrawer');
    if (drawer) drawer.style.display = 'none';
  });

  bindOnce('btnSaveSteamConfig', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_steam_config) return;
    const apiKey = (document.getElementById('steamApiKeyInput')?.value || '').trim();
    const steamId = (document.getElementById('steamId64Input')?.value || '').trim();
    const autoDetect = Boolean(document.getElementById('steamAutoDetectAppId')?.checked);

    if (!apiKey && !steamId) {
      showSteamFeedback('Please provide a Steam Web API Key and SteamID64.', true);
      return;
    }

    const saveBtn = document.getElementById('btnSaveSteamConfig');
    if (saveBtn) saveBtn.textContent = 'Connecting...';

    try {
      const pollFriends = Boolean(document.getElementById('steamFriendPollRadio')?.checked);
      const pollInterval = parseInt(document.getElementById('steamFriendPollInterval')?.value || '5', 10) || 5;
      const res = await window.pywebview.api.save_steam_config(apiKey, steamId, autoDetect, pollFriends, pollInterval);
      if (res && res.connected) {
        renderOAuthStatus({ steam: res });
        const drawer = document.getElementById('steamConfigDrawer');
        if (drawer) drawer.style.display = 'none';
        const msg = res.persona_name
          ? `Connected as ${res.persona_name} (SteamID: ${res.steam_id64})!`
          : 'Steam credentials saved and connected successfully!';
        showSteamFeedback(msg);
      } else {
        showSteamFeedback(res?.error || 'Could not verify Steam credentials.', true);
      }
    } catch (e) {
      showSteamFeedback(`Error saving Steam config: ${e}`, true);
    } finally {
      if (saveBtn) saveBtn.textContent = 'Save & Connect Steam';
    }
  });

  const onPollSettingChanged = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_steam_friend_polling) return;
    const pollRadio = document.getElementById('steamFriendPollRadio');
    const pollInterval = document.getElementById('steamFriendPollInterval');
    const enabled = Boolean(pollRadio && pollRadio.checked);
    const intervalMins = parseInt(pollInterval ? pollInterval.value : '5', 10) || 5;

    try {
      const res = await window.pywebview.api.set_steam_friend_polling(enabled, intervalMins);
      if (res && res.success) {
        showSteamFeedback(enabled ? `Friend status polling enabled (every ${intervalMins}m).` : 'Friend status polling disabled.');
      }
    } catch (e) {
      console.error('Failed to update Steam friend polling setting:', e);
      showSteamFeedback(`Failed to update friend polling: ${e.message || e}`, true);
    }
  };

  bindOnce('steamFriendPollRadio', () => {
    onPollSettingChanged();
  });

  const pollIntervalEl = document.getElementById('steamFriendPollInterval');
  if (pollIntervalEl && !pollIntervalEl.dataset.wired) {
    pollIntervalEl.dataset.wired = '1';
    pollIntervalEl.addEventListener('change', onPollSettingChanged);
  }

  bindOnce('btnDisconnectSteam', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.disconnect_steam) return;
    try {
      const res = await window.pywebview.api.disconnect_steam();
      renderOAuthStatus({ steam: res });
      const keyInput = document.getElementById('steamApiKeyInput');
      const idInput = document.getElementById('steamId64Input');
      if (keyInput) keyInput.value = '';
      if (idInput) idInput.value = '';
      showSteamFeedback('Disconnected Steam account.');
    } catch (e) {
      showSteamFeedback(`Error disconnecting Steam: ${e}`, true);
    }
  });

  // Discord & Desktop Notifications Event Handlers
  const showDiscordNotifFeedback = (msg, isErr = false) => {
    const el = document.getElementById('discordNotifFeedbackBanner');
    if (!el) return;
    el.textContent = msg;
    el.style.color = isErr ? 'var(--accent-rose)' : 'var(--accent-cyan)';
    el.style.display = 'block';
    setTimeout(() => { if (el) el.style.display = 'none'; }, 4000);
  };

  bindOnce('btnConfigureDiscordNotif', () => {
    const drawer = document.getElementById('discordNotifConfigDrawer');
    if (drawer) {
      drawer.style.display = (drawer.style.display === 'none' || !drawer.style.display) ? 'block' : 'none';
    }
  });

  bindOnce('btnCancelDiscordNotifConfig', () => {
    const drawer = document.getElementById('discordNotifConfigDrawer');
    if (drawer) drawer.style.display = 'none';
  });

  const saveEmailMonitorSettings = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_email_monitor_config) return;
    const enabled = Boolean(document.getElementById('chkEmailMonitorEnabled')?.checked);
    const verbal = Boolean(document.getElementById('chkEmailMonitorVerbal')?.checked);
    const pollInterval = parseFloat(document.getElementById('emailMonitorPollInterval')?.value || '60') || 60;
    try {
      const res = await window.pywebview.api.save_email_monitor_config(enabled, verbal, pollInterval);
      renderOAuthStatus({ email_monitoring: res });
      showOAuthFeedback('Background email monitoring settings saved.');
    } catch (e) {
      showOAuthFeedback(`Error saving email monitoring settings: ${e.message || e}`, true);
    }
  };

  for (const elId of ['chkEmailMonitorEnabled', 'chkEmailMonitorVerbal', 'emailMonitorPollInterval']) {
    const el = document.getElementById(elId);
    if (el && !el.dataset.wired) {
      el.dataset.wired = '1';
      el.addEventListener('change', saveEmailMonitorSettings);
    }
  }

  const saveDiscordNotifSettings = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_desktop_notifications_config) return;
    const enabled = Boolean(document.getElementById('chkDiscordNotifEnabled')?.checked);
    const verbal = Boolean(document.getElementById('chkDiscordNotifVerbal')?.checked);
    const includeWl = Boolean(document.getElementById('chkDiscordIncludeWhitelist')?.checked ?? document.getElementById('chkDiscordIncludeWhitelistDrawer')?.checked ?? true);
    const pollInterval = parseFloat(document.getElementById('discordNotifPollInterval')?.value || '1.5') || 1.5;
    const targetAppsStr = document.getElementById('discordNotifTargetAppsInput')?.value || 'Discord, Slack, Microsoft Teams, WhatsApp, Telegram';
    const targetApps = targetAppsStr.split(',').map(s => s.trim()).filter(Boolean);

    try {
      const res = await window.pywebview.api.save_desktop_notifications_config(enabled, verbal, pollInterval, targetApps, includeWl);
      renderOAuthStatus({ desktop_notifications: res });
      showDiscordNotifFeedback('Desktop notification settings saved.');
      const drawer = document.getElementById('discordNotifConfigDrawer');
      if (drawer) drawer.style.display = 'none';
    } catch (e) {
      showDiscordNotifFeedback(`Error saving settings: ${e.message || e}`, true);
    }
  };

  bindOnce('btnSaveDiscordNotifConfig', saveDiscordNotifSettings);

  const chkNotifEn = document.getElementById('chkDiscordNotifEnabled');
  if (chkNotifEn && !chkNotifEn.dataset.wired) {
    chkNotifEn.dataset.wired = '1';
    chkNotifEn.addEventListener('change', saveDiscordNotifSettings);
  }

  const chkNotifVerb = document.getElementById('chkDiscordNotifVerbal');
  if (chkNotifVerb && !chkNotifVerb.dataset.wired) {
    chkNotifVerb.dataset.wired = '1';
    chkNotifVerb.addEventListener('change', saveDiscordNotifSettings);
  }

  const pollIntervalSel = document.getElementById('discordNotifPollInterval');
  if (pollIntervalSel && !pollIntervalSel.dataset.wired) {
    pollIntervalSel.dataset.wired = '1';
    pollIntervalSel.addEventListener('change', saveDiscordNotifSettings);
  }

  const syncWlCheckboxes = (sourceId, targetId) => {
    const src = document.getElementById(sourceId);
    const tgt = document.getElementById(targetId);
    if (src && !src.dataset.wired) {
      src.dataset.wired = '1';
      src.addEventListener('change', () => {
        if (tgt) tgt.checked = src.checked;
        saveDiscordNotifSettings();
      });
    }
  };
  syncWlCheckboxes('chkDiscordIncludeWhitelist', 'chkDiscordIncludeWhitelistDrawer');
  syncWlCheckboxes('chkDiscordIncludeWhitelistDrawer', 'chkDiscordIncludeWhitelist');

  bindOnce('btnCheckRecentDiscordNotifs', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_recent_desktop_notifications) return;
    const container = document.getElementById('discordRecentNotifsContainer');
    const listEl = document.getElementById('discordRecentNotifsList');
    if (!container || !listEl) return;

    try {
      const res = await window.pywebview.api.get_recent_desktop_notifications(null, 10);
      container.style.display = 'block';
      const items = res.notifications || [];
      if (!items.length) {
        listEl.innerHTML = '<div style="color: var(--text-muted); font-size: 0.8rem; font-style: italic;">No recent notifications recorded.</div>';
      } else {
        listEl.innerHTML = items.map(n => `
          <div style="background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: 6px; padding: 8px 10px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 2px;">
              <span style="color: var(--accent-cyan); font-weight: 600; font-size: 0.8rem;">[${escapeSettingsHtml(n.app_name)}] ${escapeSettingsHtml(n.title || '')}</span>
              <span style="color: var(--text-muted); font-size: 0.72rem;">${escapeSettingsHtml(n.timestamp ? new Date(n.timestamp).toLocaleTimeString() : '')}</span>
            </div>
            <div style="color: var(--text-secondary); font-size: 0.78rem; word-break: break-word;">${escapeSettingsHtml(n.body || '')}</div>
          </div>
        `).join('');
      }
    } catch (e) {
      showDiscordNotifFeedback(`Could not fetch notifications: ${e.message || e}`, true);
    }
  });

  bindOnce('btnClearDiscordNotifs', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.clear_desktop_notifications) return;
    try {
      await window.pywebview.api.clear_desktop_notifications();
      const listEl = document.getElementById('discordRecentNotifsList');
      if (listEl) {
        listEl.innerHTML = '<div style="color: var(--text-muted); font-size: 0.8rem; font-style: italic;">Notification log cleared.</div>';
      }
      showDiscordNotifFeedback('Cleared recent notification history.');
    } catch (e) {
      showDiscordNotifFeedback(`Error clearing log: ${e.message || e}`, true);
    }
  });

  // Live Streaming & Broadcaster Event Handlers
  const showStreamingFeedback = (msg, isErr = false) => {
    const banner = document.getElementById('streamingFeedbackBanner');
    if (!banner) return;
    banner.style.display = msg ? 'block' : 'none';
    banner.style.color = isErr ? 'var(--accent-rose)' : 'var(--accent-cyan)';
    banner.textContent = msg || '';
    if (msg && !isErr) {
      setTimeout(() => {
        if (banner.textContent === msg) banner.style.display = 'none';
      }, 4000);
    }
  };

  bindOnce('btnConfigureStreaming', () => {
    const drawer = document.getElementById('streamingConfigDrawer');
    if (drawer) {
      drawer.style.display = drawer.style.display === 'none' ? 'block' : 'none';
    }
  });

  bindOnce('btnCancelStreamingConfig', () => {
    const drawer = document.getElementById('streamingConfigDrawer');
    if (drawer) drawer.style.display = 'none';
  });

  bindOnce('btnSaveStreamingConfig', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_streaming_config) return;
    const twId = (document.getElementById('twitchClientIdInput')?.value || '').trim();
    const twSec = (document.getElementById('twitchClientSecretInput')?.value || '').trim();
    const ytKey = (document.getElementById('youtubeApiKeyInput')?.value || '').trim();

    try {
      const res = await window.pywebview.api.save_streaming_config(
        null, null, null, twId, twSec, ytKey
      );
      renderOAuthStatus({ streaming: res });
      showStreamingFeedback('Live streaming API credentials saved.');
      const drawer = document.getElementById('streamingConfigDrawer');
      if (drawer) drawer.style.display = 'none';
    } catch (e) {
      showStreamingFeedback(`Error saving streaming credentials: ${e.message || e}`, true);
    }
  });

  const saveStreamingToggleSettings = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_streaming_config) return;
    const enabled = Boolean(document.getElementById('chkStreamingEnabled')?.checked);
    const verbal = Boolean(document.getElementById('chkStreamingVerbal')?.checked);
    const pollInterval = parseInt(document.getElementById('streamingPollInterval')?.value || '120', 10);

    try {
      const res = await window.pywebview.api.save_streaming_config(enabled, pollInterval, verbal);
      renderOAuthStatus({ streaming: res });
      showStreamingFeedback('Updated live streaming preferences.');
    } catch (e) {
      showStreamingFeedback(`Error updating settings: ${e.message || e}`, true);
    }
  };

  const chkStreamEn = document.getElementById('chkStreamingEnabled');
  if (chkStreamEn && !chkStreamEn.dataset.wired) {
    chkStreamEn.dataset.wired = '1';
    chkStreamEn.addEventListener('change', saveStreamingToggleSettings);
  }

  const chkStreamVerb = document.getElementById('chkStreamingVerbal');
  if (chkStreamVerb && !chkStreamVerb.dataset.wired) {
    chkStreamVerb.dataset.wired = '1';
    chkStreamVerb.addEventListener('change', saveStreamingToggleSettings);
  }

  const streamPollSel = document.getElementById('streamingPollInterval');
  if (streamPollSel && !streamPollSel.dataset.wired) {
    streamPollSel.dataset.wired = '1';
    streamPollSel.addEventListener('change', saveStreamingToggleSettings);
  }

  bindOnce('btnAddStreamChannel', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.add_stream_channel) return;
    const plat = (document.getElementById('newStreamPlatform')?.value || 'twitch').trim();
    const chanInput = document.getElementById('newStreamChannelInput');
    const dispInput = document.getElementById('newStreamDisplayInput');
    const chan = (chanInput?.value || '').trim();
    const disp = (dispInput?.value || '').trim();

    if (!chan) {
      showStreamingFeedback('Please enter a creator username or channel ID.', true);
      return;
    }

    try {
      const res = await window.pywebview.api.add_stream_channel(plat, chan, disp);
      if (res && res.success) {
        renderOAuthStatus({ streaming: res.status });
        showStreamingFeedback(`Added ${disp || chan} to your ${plat} watchlist!`);
        if (chanInput) chanInput.value = '';
        if (dispInput) dispInput.value = '';
      } else {
        showStreamingFeedback(res?.error || 'Failed adding channel.', true);
      }
    } catch (e) {
      showStreamingFeedback(`Error adding channel: ${e.message || e}`, true);
    }
  });

  bindOnce('btnCheckStreamingNow', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.check_live_streams_now) return;
    const container = document.getElementById('streamingLiveResultsContainer');
    const listEl = document.getElementById('streamingLiveResultsList');
    if (!container || !listEl) return;

    listEl.innerHTML = '<div style="color: var(--accent-cyan); font-size: 0.8rem; font-style: italic;">Checking live broadcasts across Twitch &amp; YouTube...</div>';
    container.style.display = 'block';

    try {
      const res = await window.pywebview.api.check_live_streams_now();
      const streams = res.streams || [];
      if (!streams.length) {
        listEl.innerHTML = '<div style="color: var(--text-muted); font-size: 0.8rem; font-style: italic;">No watchlist channels returned broadcast data.</div>';
      } else {
        listEl.innerHTML = streams.map(s => {
          const isLive = Boolean(s.is_live);
          const platBadge = s.platform === 'twitch'
            ? '<span style="background: #9333ea; color: #fff; font-size: 0.68rem; font-weight: 700; padding: 1px 5px; border-radius: 3px;">TWITCH</span>'
            : '<span style="background: #dc2626; color: #fff; font-size: 0.68rem; font-weight: 700; padding: 1px 5px; border-radius: 3px;">YOUTUBE</span>';
          const livePill = isLive
            ? '<span style="color: var(--accent-emerald); font-weight: 700; font-size: 0.75rem; display: inline-flex; align-items: center; gap: 4px;">● LIVE</span>'
            : '<span style="color: var(--text-muted); font-size: 0.75rem;">OFFLINE</span>';

          const viewers = isLive && s.viewer_count ? ` • ${Number(s.viewer_count).toLocaleString()} viewers` : '';
          const category = s.game_or_category ? ` • ${escapeSettingsHtml(s.game_or_category)}` : '';
          const title = s.title ? `<div style="color: var(--text-secondary); font-size: 0.78rem; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${escapeSettingsHtml(s.title)}</div>` : '';
          const safeUrl = safeSettingsHttpUrl(s.url);
          const link = safeUrl ? `<a href="${escapeSettingsHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" style="color: var(--accent-cyan); font-size: 0.74rem; text-decoration: none; margin-left: auto;">Open Stream ↗</a>` : '';

          return `
            <div style="background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: 6px; padding: 8px 10px;">
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                ${platBadge}
                <strong style="color: var(--text-main); font-size: 0.84rem;">${escapeSettingsHtml(s.channel_name)}</strong>
                ${livePill}
                <span style="color: var(--text-muted); font-size: 0.75rem;">${category}${viewers}</span>
                ${link}
              </div>
              ${title}
            </div>
          `;
        }).join('');
      }
    } catch (e) {
      listEl.innerHTML = `<div style="color: var(--accent-rose); font-size: 0.8rem;">Could not query live streams: ${escapeSettingsHtml(e.message || e)}</div>`;
    }
  });

  bindOnce('btnConnectTwitchOAuth', async () => {
    if (!window.pywebview?.api?.start_oauth_flow) return;
    const cid = (document.getElementById('twitchClientIdInput')?.value || '').trim();
    const sec = (document.getElementById('twitchClientSecretInput')?.value || '').trim();
    if (cid && !cid.includes('••••')) {
      const payload = { client_id: cid };
      if (sec && !sec.includes('••••')) payload.client_secret = sec;
      await window.pywebview.api.save_oauth_client_config('twitch', payload);
    }
    const res = await window.pywebview.api.start_oauth_flow('twitch');
    if (res && res.success) {
      showStreamingFeedback(res.message || 'Complete Twitch sign-in in your browser...');
    } else {
      showStreamingFeedback(res?.error || 'Could not start Twitch OAuth flow.', true);
    }
  });

  bindOnce('btnDisconnectTwitchOAuth', async () => {
    if (!window.pywebview?.api?.disconnect_oauth_provider) return;
    const res = await window.pywebview.api.disconnect_oauth_provider('twitch');
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showStreamingFeedback('Disconnected Twitch account.');
    }
  });

  bindOnce('btnConnectYouTubeOAuth', async () => {
    if (!window.pywebview?.api?.start_oauth_flow) return;
    const res = await window.pywebview.api.start_oauth_flow('google');
    if (res && res.success) {
      showStreamingFeedback(res.message || 'Complete Google sign-in in your browser...');
    } else {
      showStreamingFeedback(res?.error || 'Could not start Google OAuth flow.', true);
    }
  });

  bindOnce('btnDisconnectYouTubeOAuth', async () => {
    if (!window.pywebview?.api?.disconnect_oauth_provider) return;
    const res = await window.pywebview.api.disconnect_oauth_provider('google');
    if (res && res.success) {
      renderOAuthStatus(res.status);
      showStreamingFeedback('Disconnected Google account.');
    }
  });

  bindOnce('btnSyncTwitchFollows', async () => {
    if (!window.pywebview?.api?.sync_twitch_follows) return;
    showStreamingFeedback('Fetching followed creators from Twitch...');
    try {
      const res = await window.pywebview.api.sync_twitch_follows();
      if (res && res.success) {
        renderOAuthStatus({ streaming: res.status });
        showStreamingFeedback(`Synced ${res.added_count} new followed creator(s) from Twitch! (Total: ${res.total_count})`);
      } else {
        showStreamingFeedback(res?.error || res?.message || 'Could not sync Twitch follows.', true);
      }
    } catch (err) {
      showStreamingFeedback(`Error syncing Twitch follows: ${err.message || err}`, true);
    }
  });

  bindOnce('btnSyncYouTubeSubscriptions', async () => {
    if (!window.pywebview?.api?.sync_youtube_subscriptions) return;
    showStreamingFeedback('Fetching subscriptions from YouTube Data API...');
    try {
      const res = await window.pywebview.api.sync_youtube_subscriptions();
      if (res && res.success) {
        renderOAuthStatus({ streaming: res.status });
        showStreamingFeedback(`Synced ${res.added_count} new subscribed channel(s) from YouTube! (Total: ${res.total_count})`);
      } else {
        showStreamingFeedback(res?.error || res?.message || 'Could not sync YouTube subscriptions.', true);
      }
    } catch (err) {
      showStreamingFeedback(`Error syncing YouTube subscriptions: ${err.message || err}`, true);
    }
  });

  bindOnce('btnCloseStreamingResults', () => {
    const container = document.getElementById('streamingLiveResultsContainer');
    if (container) container.style.display = 'none';
  });

  // Instant Replay Capture Event Handlers
  const selBackend = document.getElementById('selReplayCaptureBackend');
  const obsDrawer = document.getElementById('replayObsConfigDrawer');
  if (selBackend && !selBackend.dataset.wiredReplay) {
    selBackend.dataset.wiredReplay = '1';
    selBackend.addEventListener('change', () => {
      if (obsDrawer) {
        obsDrawer.style.display = selBackend.value === 'obs_websocket' ? 'block' : 'none';
      }
    });
  }

  const showReplayFeedback = (msg, isErr = false) => {
    const banner = document.getElementById('replayFeedbackBanner');
    if (!banner) return;
    banner.style.display = 'block';
    banner.style.color = isErr ? 'var(--accent-rose)' : 'var(--accent-cyan)';
    banner.textContent = msg;
    setTimeout(() => { banner.style.display = 'none'; }, 4000);
  };

  bindOnce('btnSaveReplayConfig', async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_replay_capture_config) return;
    const enabled = Boolean(document.getElementById('chkReplayCaptureEnabled')?.checked);
    const backend = document.getElementById('selReplayCaptureBackend')?.value || 'shadowplay';
    const spoken = (document.getElementById('txtReplaySpokenConfirmation')?.value || 'Captured.').trim();
    const obsHost = (document.getElementById('txtReplayObsHost')?.value || 'localhost').trim();
    const obsPort = parseInt(document.getElementById('numReplayObsPort')?.value || '4455', 10);
    const obsPassword = document.getElementById('txtReplayObsPassword')?.value || '';

    try {
      const res = await window.pywebview.api.save_replay_capture_config(
        enabled, backend, spoken, obsHost, obsPort, obsPassword
      );
      renderOAuthStatus({ replay_capture: res });
      showReplayFeedback(`Replay capture preferences saved (${backend}).`);
    } catch (e) {
      showReplayFeedback(`Error saving replay settings: ${e.message || e}`, true);
    }
  });

  const chkReplayEn = document.getElementById('chkReplayCaptureEnabled');
  if (chkReplayEn && !chkReplayEn.dataset.wired) {
    chkReplayEn.dataset.wired = '1';
    chkReplayEn.addEventListener('change', async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_replay_capture_config) return;
      const enabled = Boolean(chkReplayEn.checked);
      try {
        const res = await window.pywebview.api.save_replay_capture_config(enabled);
        renderOAuthStatus({ replay_capture: res });
        showReplayFeedback(enabled ? 'Instant replay capture enabled.' : 'Instant replay capture disabled.');
      } catch (e) {
        showReplayFeedback(`Error toggling replay: ${e.message || e}`, true);
      }
    });
  }
}

function wireTtsChangeListener() {
  // Legacy TTS endpoint dropdown removed; Gemini 4 Live voice picker handles voice selection.
}

// Attach listener when document is ready
if (typeof document !== "undefined") {
  const initSettingsOnReady = () => {
    wireSettingsAccordions();
    wireTierEndpointControls();
    wireTtsChangeListener();
    wireOAuthAccountButtons();
    wireGeminiKeyGuideModal();
    wireCompanionDeckControls();
    wireDriveSyncControls();
    wireVrHudControls();
    loadAudioDuckingUI();
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSettingsOnReady);
  } else {
    initSettingsOnReady();
  }

  window.addEventListener("pywebviewready", () => {
    wireSettingsAccordions();
    wireOAuthAccountButtons();
    wireGeminiKeyGuideModal();
    wireCompanionDeckControls();
    wireDriveSyncControls();
    wireVrHudControls();
    loadSettingsUI();
  });
}

let _companionQrVisible = false;
let _companionQrHideTimer = null;
let _companionTunnelPollTimer = null;
let _companionTunnelPollCount = 0;

function stopCompanionTunnelPoll() {
  clearTimeout(_companionTunnelPollTimer);
  _companionTunnelPollTimer = null;
  _companionTunnelPollCount = 0;
}

function scheduleCompanionTunnelPoll() {
  clearTimeout(_companionTunnelPollTimer);
  if (_companionTunnelPollCount >= 15) return;
  _companionTunnelPollTimer = setTimeout(async () => {
    _companionTunnelPollCount += 1;
    await loadCompanionDeckSettings();
  }, 2000);
}

function setCompanionQrVisible(visible) {
  _companionQrVisible = Boolean(visible);
  clearTimeout(_companionQrHideTimer);
  _companionQrHideTimer = null;

  const qrEl = document.getElementById('companion-qr-container');
  const phEl = document.getElementById('companion-qr-hidden-placeholder');
  const toggleBtn = document.getElementById('btn-companion-toggle-qr');

  if (qrEl) qrEl.style.display = _companionQrVisible ? 'flex' : 'none';
  if (phEl) phEl.style.display = _companionQrVisible ? 'none' : 'flex';
  if (toggleBtn) toggleBtn.textContent = _companionQrVisible ? '🙈 Hide QR Code' : '👁️ Show QR Code';

  if (_companionQrVisible) {
    _companionQrHideTimer = setTimeout(() => {
      setCompanionQrVisible(false);
    }, 60000);
  }
}

function updateCompanionConnectedCount(count) {
  const badge = document.getElementById('companion-connected-badge');
  if (!badge) return;
  const n = Number(count || 0);
  badge.textContent = n === 1 ? '1 device connected' : `${n} devices connected`;
  badge.className = `step-status-pill ${n > 0 ? 'done' : 'pending'}`;
}

function normalizeCompanionModeUi(rawMode) {
  const v = String(rawMode || 'lan_only').trim().toLowerCase();
  if (v === 'lan' || v === 'lan_only') return 'lan_only';
  if (v === 'tunnel' || v === 'cloudflare_quick') return 'cloudflare_quick';
  if (v === 'named' || v === 'cloudflare_named') return 'cloudflare_named';
  return 'lan_only';
}

function renderCompanionDeckStatus(status) {
  if (!status || typeof status !== 'object') return;
  const chk = document.getElementById('chk-companion-enabled');
  const keepSleepChk = document.getElementById('chk-companion-keep-screen-asleep');
  const modeSel = document.getElementById('select-companion-mode');
  const namedPanel = document.getElementById('companion-named-tunnel-panel');
  const namedUrlInp = document.getElementById('input-companion-named-url');
  const namedOriginHint = document.getElementById('companion-named-origin-hint');
  const tokenBadge = document.getElementById('companion-tunnel-token-badge');
  const clearTokenBtn = document.getElementById('btn-companion-clear-tunnel-token');
  const portInp = document.getElementById('input-companion-port');
  const ttlSel = document.getElementById('select-companion-ttl');
  const handSel = document.getElementById('select-companion-handedness');
  const urlLbl = document.getElementById('companion-url-label');
  const urlInp = document.getElementById('companion-url-display');
  const refreshTunnelBtn = document.getElementById('btn-companion-refresh-tunnel');
  const pinEl = document.getElementById('companion-pin-display');
  const qrEl = document.getElementById('companion-qr-container');
  const stateEl = document.getElementById('companion-server-state');
  const errEl = document.getElementById('companion-error-banner');
  const fwRow = document.getElementById('companion-firewall-row');
  const revokeBtn = document.getElementById('btn-companion-revoke-sessions');
  const totpBadge = document.getElementById('companion-totp-badge');
  const totpEnableBtn = document.getElementById('btn-companion-totp-enable');
  const totpDisableBtn = document.getElementById('btn-companion-totp-disable');

  const mode = normalizeCompanionModeUi(status.connection_mode);
  const isTunnelMode = mode === 'cloudflare_quick' || mode === 'cloudflare_named';
  const tun = (status.tunnel && typeof status.tunnel === 'object') ? status.tunnel : {};

  if (chk) chk.checked = Boolean(status.enabled);
  if (keepSleepChk) keepSleepChk.checked = status.keep_screen_asleep !== false;
  if (modeSel) modeSel.value = mode;
  if (portInp && status.port) portInp.value = String(status.port);
  if (ttlSel && status.session_ttl_hours) ttlSel.value = String(status.session_ttl_hours);
  if (handSel && status.mic_handedness) handSel.value = status.mic_handedness === 'left' ? 'left' : 'right';
  if (refreshTunnelBtn) {
    refreshTunnelBtn.style.display = (isTunnelMode && status.enabled) ? 'inline-flex' : 'none';
  }
  if (isTunnelMode && status.enabled && (!status.url || tun.status === 'starting' || tun.status === 'downloading')) {
    scheduleCompanionTunnelPoll();
  } else {
    stopCompanionTunnelPoll();
  }

  if (namedPanel) {
    namedPanel.style.display = mode === 'cloudflare_named' ? 'block' : 'none';
  }
  const namedGuideWrap = document.getElementById('companion-named-guide-wrap');
  if (namedGuideWrap) {
    namedGuideWrap.style.display = mode === 'cloudflare_named' ? 'block' : 'none';
  }
  if (namedOriginHint) {
    namedOriginHint.textContent = `http://localhost:${status.port || 8765}`;
  }
  if (namedUrlInp && document.activeElement !== namedUrlInp) {
    namedUrlInp.value = status.named_tunnel_url || '';
  }
  const hasToken = Boolean(status.has_tunnel_token);
  if (tokenBadge) {
    tokenBadge.textContent = hasToken ? 'Token Saved (Encrypted)' : 'Not Set';
    tokenBadge.className = `step-status-pill ${hasToken ? 'done' : 'pending'}`;
  }
  if (clearTokenBtn) {
    clearTokenBtn.style.display = hasToken ? 'inline-flex' : 'none';
  }

  if (urlLbl) {
    urlLbl.textContent = mode === 'cloudflare_named'
      ? 'Static Named Tunnel URL (1-Tap QR Login)'
      : (mode === 'cloudflare_quick'
        ? 'HTTPS Tunnel URL (1-Tap QR Login)'
        : 'Direct LAN URL (1-Tap QR Login)');
  }
  if (urlInp) {
    urlInp.value = status.url || (isTunnelMode && status.enabled ? (tun.message || 'Starting HTTPS tunnel...') : '');
  }
  if (pinEl) pinEl.textContent = status.pin || '------';
  if (qrEl) {
    if (status.qr_svg) {
      qrEl.innerHTML = status.qr_svg;
    } else if (isTunnelMode && status.enabled) {
      qrEl.innerHTML = `<span style="color:#0b0f19;font-size:0.78rem;font-weight:600;padding:8px;">${escapeSettingsHtml(tun.message || 'Starting HTTPS tunnel...')}</span>`;
    } else {
      qrEl.innerHTML = '<span style="color:var(--text-muted);font-size:0.75rem;">QR unavailable</span>';
    }
  }
  setCompanionQrVisible(_companionQrVisible);

  const activeSessions = Number(status.active_session_count || 0);
  if (revokeBtn) {
    revokeBtn.textContent = `🚪 Revoke All Phone Sessions (${activeSessions} active)`;
  }

  const totpOn = Boolean(status.totp_enabled);
  if (totpBadge) {
    totpBadge.textContent = totpOn ? 'Enabled' : 'Disabled';
    totpBadge.className = `step-status-pill ${totpOn ? 'done' : 'pending'}`;
  }
  if (totpEnableBtn) totpEnableBtn.style.display = totpOn ? 'none' : 'inline-flex';
  if (totpDisableBtn) totpDisableBtn.style.display = totpOn ? 'inline-flex' : 'none';

  if (stateEl) {
    if (!status.running) {
      stateEl.textContent = 'Stopped (enable toggle to start)';
      stateEl.style.color = '';
    } else if (isTunnelMode) {
      if (tun.status === 'running') {
        stateEl.textContent = mode === 'cloudflare_named' ? 'Named Tunnel Connected' : 'HTTPS Tunnel Connected';
        stateEl.style.color = 'var(--accent-emerald)';
      } else if (tun.status === 'error') {
        stateEl.textContent = 'Tunnel Error';
        stateEl.style.color = 'var(--accent-rose)';
      } else {
        stateEl.textContent = tun.message || 'Connecting HTTPS tunnel...';
        stateEl.style.color = 'var(--accent-amber)';
      }
    } else {
      stateEl.textContent = `Listening on ${status.lan_ip || 'LAN'}:${status.port}`;
      stateEl.style.color = 'var(--accent-emerald)';
    }
  }
  if (errEl) {
    if (status.error) {
      errEl.textContent = String(status.error);
      errEl.style.display = 'block';
    } else {
      errEl.textContent = '';
      errEl.style.display = 'none';
    }
  }
  if (fwRow) {
    fwRow.style.display = isTunnelMode ? 'none' : 'flex';
  }
  const fwStatusEl = document.getElementById('companion-firewall-status');
  const fwBtn = document.getElementById('btn-companion-firewall');
  if (fwStatusEl && status.firewall) {
    const fw = status.firewall;
    fwStatusEl.textContent = fw.message || '';
    fwStatusEl.style.color = fw.blocked ? 'var(--accent-rose)' : (fw.allowed ? 'var(--accent-emerald)' : '#fbbf24');
    if (fwBtn) {
      fwBtn.textContent = fw.blocked ? 'Fix Blocked Firewall Rule' : (fw.allowed ? 'Re-apply Firewall Rule' : 'Allow in Windows Firewall');
    }
  }
  updateCompanionConnectedCount(status.connected_count || 0);
}

async function loadCompanionDeckSettings() {
  if (typeof window === "undefined" || !window.pywebview || !window.pywebview.api || !window.pywebview.api.get_companion_deck_status) {
    return;
  }
  try {
    const status = await window.pywebview.api.get_companion_deck_status();
    renderCompanionDeckStatus(status);
  } catch (err) {
    console.warn("Could not load Companion Deck status:", err);
  }
}
if (typeof window !== "undefined") {
  window.loadCompanionDeckSettings = loadCompanionDeckSettings;
}

function wireGeminiKeyGuideModal() {
  const modal = document.getElementById('modal-gemini-key-guide');
  const openBtn = document.getElementById('btn-open-gemini-key-guide');
  const closeBtn = document.getElementById('btn-close-gemini-key-guide');
  const doneBtn = document.getElementById('btn-done-gemini-key-guide');
  if (openBtn && modal && openBtn.dataset.wired !== "true") {
    openBtn.dataset.wired = "true";
    openBtn.addEventListener("click", () => modal.classList.remove("hidden"));
  }
  if (closeBtn && modal && closeBtn.dataset.wired !== "true") {
    closeBtn.dataset.wired = "true";
    closeBtn.addEventListener("click", () => modal.classList.add("hidden"));
  }
  if (doneBtn && modal && doneBtn.dataset.wired !== "true") {
    doneBtn.dataset.wired = "true";
    doneBtn.addEventListener("click", () => modal.classList.add("hidden"));
  }
  if (modal && modal.dataset.wiredBackdrop !== "true") {
    modal.dataset.wiredBackdrop = "true";
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.classList.add("hidden");
    });
    modal.querySelectorAll("a.cf-guide-ext-link").forEach((linkEl) => {
      linkEl.addEventListener("click", (e) => {
        e.preventDefault();
        const href = linkEl.getAttribute("href");
        if (!href) return;
        if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external_url) {
          window.pywebview.api.open_external_url(href);
        } else {
          window.open(href, "_blank", "noopener,noreferrer");
        }
      });
    });
  }
  if (typeof document !== "undefined" && !document.body?.dataset?.wiredGuideModals) {
    if (document.body) document.body.dataset.wiredGuideModals = "true";
    document.addEventListener("click", (e) => {
      const target = e.target;
      if (!target || typeof target.closest !== "function") return;
      if (target.closest("#btn-open-gemini-key-guide")) {
        document.getElementById("modal-gemini-key-guide")?.classList.remove("hidden");
        return;
      }
      if (target.closest("#btn-close-gemini-key-guide") || target.closest("#btn-done-gemini-key-guide")) {
        document.getElementById("modal-gemini-key-guide")?.classList.add("hidden");
        return;
      }
      if (target.closest("#btn-open-cf-named-guide")) {
        document.getElementById("modal-cf-named-guide")?.classList.remove("hidden");
        return;
      }
      if (target.closest("#btn-close-cf-named-guide") || target.closest("#btn-done-cf-named-guide")) {
        document.getElementById("modal-cf-named-guide")?.classList.add("hidden");
        return;
      }
      const guideLink = target.closest("#modal-gemini-key-guide a.cf-guide-ext-link, #modal-cf-named-guide a.cf-guide-ext-link");
      if (guideLink) {
        e.preventDefault();
        const href = guideLink.getAttribute("href");
        if (!href) return;
        if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external_url) {
          window.pywebview.api.open_external_url(href);
        } else {
          window.open(href, "_blank", "noopener,noreferrer");
        }
      }
    });
  }
}

function wireCompanionDeckControls() {
  const chk = document.getElementById('chk-companion-enabled');
  const keepSleepChk = document.getElementById('chk-companion-keep-screen-asleep');
  const modeSel = document.getElementById('select-companion-mode');
  const portInp = document.getElementById('input-companion-port');
  const ttlSel = document.getElementById('select-companion-ttl');
  const handSel = document.getElementById('select-companion-handedness');
  const regenBtn = document.getElementById('btn-companion-regen');
  const copyBtn = document.getElementById('btn-companion-copy-url');
  const refreshTunnelBtn = document.getElementById('btn-companion-refresh-tunnel');
  const toggleQrBtn = document.getElementById('btn-companion-toggle-qr');
  const revokeBtn = document.getElementById('btn-companion-revoke-sessions');
  const totpEnableBtn = document.getElementById('btn-companion-totp-enable');
  const totpDisableBtn = document.getElementById('btn-companion-totp-disable');
  const totpSetupPanel = document.getElementById('companion-totp-setup-panel');
  const totpQrEl = document.getElementById('companion-totp-qr');
  const totpSecretEl = document.getElementById('companion-totp-secret-text');
  const totpCodeInp = document.getElementById('input-companion-totp-code');
  const totpConfirmBtn = document.getElementById('btn-companion-totp-confirm');
  const totpCancelBtn = document.getElementById('btn-companion-totp-cancel');
  const totpErrEl = document.getElementById('companion-totp-error');
  const openSetupBtn = document.getElementById('btn-open-companion-setup');

  if (openSetupBtn && openSetupBtn.dataset.wired !== "true") {
    openSetupBtn.dataset.wired = "true";
    openSetupBtn.addEventListener("click", () => {
      if (window.SolenethCompanionSetupHelper && typeof window.SolenethCompanionSetupHelper.open === "function") {
        window.SolenethCompanionSetupHelper.open();
      }
    });
  }

  setCompanionQrVisible(false);

  const applyCompanionConfig = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_companion_deck_enabled) return;
    const portVal = portInp ? parseInt(portInp.value, 10) : 8765;
    const validPort = Number.isFinite(portVal) && portVal >= 1024 && portVal <= 65535 ? portVal : null;
    const modeVal = modeSel ? modeSel.value : null;
    const status = await window.pywebview.api.set_companion_deck_enabled(
      chk ? chk.checked : false,
      validPort,
      modeVal
    );
    renderCompanionDeckStatus(status);
  };

  if (chk && chk.dataset.wired !== "true") {
    chk.dataset.wired = "true";
    chk.addEventListener("change", applyCompanionConfig);
  }

  if (keepSleepChk && keepSleepChk.dataset.wired !== "true") {
    keepSleepChk.dataset.wired = "true";
    keepSleepChk.addEventListener("change", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_companion_keep_screen_asleep) return;
      const res = await window.pywebview.api.set_companion_keep_screen_asleep(Boolean(keepSleepChk.checked));
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }

  if (modeSel && modeSel.dataset.wired !== "true") {
    modeSel.dataset.wired = "true";
    modeSel.addEventListener("change", async () => {
      const guideWrap = document.getElementById('companion-named-guide-wrap');
      if (guideWrap) {
        guideWrap.style.display = modeSel.value === 'cloudflare_named' ? 'block' : 'none';
      }
      if (window.pywebview && window.pywebview.api && window.pywebview.api.set_companion_connection_mode) {
        const res = await window.pywebview.api.set_companion_connection_mode(modeSel.value);
        if (res && res.status) renderCompanionDeckStatus(res.status);
        return;
      }
      await applyCompanionConfig();
    });
  }

  const cfGuideModal = document.getElementById('modal-cf-named-guide');
  const openCfGuideBtn = document.getElementById('btn-open-cf-named-guide');
  const closeCfGuideBtn = document.getElementById('btn-close-cf-named-guide');
  const doneCfGuideBtn = document.getElementById('btn-done-cf-named-guide');
  if (openCfGuideBtn && cfGuideModal && openCfGuideBtn.dataset.wired !== "true") {
    openCfGuideBtn.dataset.wired = "true";
    openCfGuideBtn.addEventListener("click", () => cfGuideModal.classList.remove("hidden"));
  }
  if (closeCfGuideBtn && cfGuideModal && closeCfGuideBtn.dataset.wired !== "true") {
    closeCfGuideBtn.dataset.wired = "true";
    closeCfGuideBtn.addEventListener("click", () => cfGuideModal.classList.add("hidden"));
  }
  if (doneCfGuideBtn && cfGuideModal && doneCfGuideBtn.dataset.wired !== "true") {
    doneCfGuideBtn.dataset.wired = "true";
    doneCfGuideBtn.addEventListener("click", () => cfGuideModal.classList.add("hidden"));
  }
  if (cfGuideModal && cfGuideModal.dataset.wiredBackdrop !== "true") {
    cfGuideModal.dataset.wiredBackdrop = "true";
    cfGuideModal.addEventListener("click", (e) => {
      if (e.target === cfGuideModal) cfGuideModal.classList.add("hidden");
    });
    cfGuideModal.querySelectorAll("a.cf-guide-ext-link").forEach((linkEl) => {
      linkEl.addEventListener("click", (e) => {
        e.preventDefault();
        const href = linkEl.getAttribute("href");
        if (!href) return;
        if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external_url) {
          window.pywebview.api.open_external_url(href);
        } else {
          window.open(href, "_blank", "noopener,noreferrer");
        }
      });
    });
  }

  const namedUrlInp = document.getElementById('input-companion-named-url');
  const saveNamedUrlBtn = document.getElementById('btn-companion-save-named-url');
  const saveNamedUrl = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_companion_connection_mode) return;
    const urlVal = namedUrlInp ? namedUrlInp.value.trim() : '';
    const res = await window.pywebview.api.set_companion_connection_mode('cloudflare_named', urlVal);
    if (res && res.status) renderCompanionDeckStatus(res.status);
    if (res && res.success === false) {
      const errEl = document.getElementById('companion-error-banner');
      if (errEl) {
        errEl.textContent = res.error || 'Invalid URL';
        errEl.style.display = 'block';
      }
    }
  };
  if (saveNamedUrlBtn && saveNamedUrlBtn.dataset.wired !== "true") {
    saveNamedUrlBtn.dataset.wired = "true";
    saveNamedUrlBtn.addEventListener("click", saveNamedUrl);
  }
  if (namedUrlInp && namedUrlInp.dataset.wired !== "true") {
    namedUrlInp.dataset.wired = "true";
    namedUrlInp.addEventListener("change", saveNamedUrl);
  }

  const tunnelTokInp = document.getElementById('input-companion-tunnel-token');
  const saveTunnelTokBtn = document.getElementById('btn-companion-save-tunnel-token');
  const clearTunnelTokBtn = document.getElementById('btn-companion-clear-tunnel-token');
  if (saveTunnelTokBtn && saveTunnelTokBtn.dataset.wired !== "true") {
    saveTunnelTokBtn.dataset.wired = "true";
    saveTunnelTokBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_companion_tunnel_token) return;
      const tokVal = tunnelTokInp ? tunnelTokInp.value.trim() : '';
      if (!tokVal) return;
      const res = await window.pywebview.api.save_companion_tunnel_token(tokVal);
      if (res && res.success && tunnelTokInp) tunnelTokInp.value = '';
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }
  if (clearTunnelTokBtn && clearTunnelTokBtn.dataset.wired !== "true") {
    clearTunnelTokBtn.dataset.wired = "true";
    clearTunnelTokBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.clear_companion_tunnel_token) return;
      const res = await window.pywebview.api.clear_companion_tunnel_token();
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }

  const customPinInp = document.getElementById('input-companion-custom-pin');
  const savePinBtn = document.getElementById('btn-companion-save-pin');
  const handleSaveCustomPin = async () => {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_companion_pin) return;
    const rawVal = customPinInp ? customPinInp.value.replace(/\D/g, '').slice(0, 6) : '';
    const errEl = document.getElementById('companion-error-banner');
    const res = await window.pywebview.api.set_companion_pin(rawVal);
    if (res && res.status) renderCompanionDeckStatus(res.status);
    if (res && res.success) {
      if (customPinInp) customPinInp.value = '';
      if (errEl) errEl.style.display = 'none';
      if (savePinBtn) {
        const orig = savePinBtn.textContent;
        savePinBtn.textContent = 'Saved ✓';
        setTimeout(() => { savePinBtn.textContent = orig; }, 1400);
      }
    } else if (errEl) {
      errEl.textContent = (res && res.error) || 'PIN must be exactly 6 digits (0-9).';
      errEl.style.display = 'block';
    }
  };
  if (customPinInp && customPinInp.dataset.wired !== "true") {
    customPinInp.dataset.wired = "true";
    customPinInp.addEventListener("input", () => {
      customPinInp.value = customPinInp.value.replace(/\D/g, '').slice(0, 6);
    });
    customPinInp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        handleSaveCustomPin();
      }
    });
  }
  if (savePinBtn && savePinBtn.dataset.wired !== "true") {
    savePinBtn.dataset.wired = "true";
    savePinBtn.addEventListener("click", handleSaveCustomPin);
  }

  if (portInp && portInp.dataset.wired !== "true") {
    portInp.dataset.wired = "true";
    portInp.addEventListener("change", async () => {
      const portVal = parseInt(portInp.value, 10);
      if (!Number.isFinite(portVal) || portVal < 1024 || portVal > 65535) return;
      await applyCompanionConfig();
    });
  }

  if (ttlSel && ttlSel.dataset.wired !== "true") {
    ttlSel.dataset.wired = "true";
    ttlSel.addEventListener("change", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_companion_session_ttl) return;
      const hours = parseInt(ttlSel.value, 10);
      if (!Number.isFinite(hours)) return;
      const res = await window.pywebview.api.set_companion_session_ttl(hours);
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }

  if (handSel && handSel.dataset.wired !== "true") {
    handSel.dataset.wired = "true";
    handSel.addEventListener("change", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.set_companion_mic_handedness) return;
      const res = await window.pywebview.api.set_companion_mic_handedness(handSel.value);
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }

  if (refreshTunnelBtn && refreshTunnelBtn.dataset.wired !== "true") {
    refreshTunnelBtn.dataset.wired = "true";
    refreshTunnelBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.refresh_companion_tunnel) return;
      refreshTunnelBtn.disabled = true;
      const origText = refreshTunnelBtn.textContent;
      refreshTunnelBtn.textContent = 'Refreshing...';
      _companionTunnelPollCount = 0;
      try {
        const res = await window.pywebview.api.refresh_companion_tunnel();
        if (res && res.status) renderCompanionDeckStatus(res.status);
      } finally {
        refreshTunnelBtn.disabled = false;
        refreshTunnelBtn.textContent = origText;
      }
    });
  }

  if (toggleQrBtn && toggleQrBtn.dataset.wired !== "true") {
    toggleQrBtn.dataset.wired = "true";
    toggleQrBtn.addEventListener("click", () => {
      setCompanionQrVisible(!_companionQrVisible);
    });
    // Auto-hide QR on tab switch or window backgrounding
    document.addEventListener("click", (ev) => {
      if (!_companionQrVisible) return;
      const target = ev.target;
      if (target && target.closest && target.closest('.nav-btn, .tab-btn, .settings-nav-item, [data-tab]')) {
        setCompanionQrVisible(false);
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden" && _companionQrVisible) {
        setCompanionQrVisible(false);
      }
    });
  }

  if (regenBtn && regenBtn.dataset.wired !== "true") {
    regenBtn.dataset.wired = "true";
    regenBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.regenerate_companion_deck_auth) return;
      const status = await window.pywebview.api.regenerate_companion_deck_auth();
      renderCompanionDeckStatus(status);
    });
  }

  if (revokeBtn && revokeBtn.dataset.wired !== "true") {
    revokeBtn.dataset.wired = "true";
    revokeBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.revoke_all_companion_sessions) return;
      const res = await window.pywebview.api.revoke_all_companion_sessions();
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }

  if (totpEnableBtn && totpEnableBtn.dataset.wired !== "true") {
    totpEnableBtn.dataset.wired = "true";
    totpEnableBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.init_companion_totp_setup) return;
      if (totpErrEl) totpErrEl.style.display = 'none';
      const res = await window.pywebview.api.init_companion_totp_setup();
      if (!res || !res.success) return;
      if (totpQrEl) totpQrEl.innerHTML = res.qr_svg || '';
      if (totpSecretEl) totpSecretEl.textContent = res.secret || '';
      if (totpCodeInp) totpCodeInp.value = '';
      if (totpSetupPanel) totpSetupPanel.style.display = 'block';
    });
  }

  if (totpConfirmBtn && totpConfirmBtn.dataset.wired !== "true") {
    totpConfirmBtn.dataset.wired = "true";
    totpConfirmBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.confirm_companion_totp_setup) return;
      const code = (totpCodeInp ? totpCodeInp.value : '').trim();
      const res = await window.pywebview.api.confirm_companion_totp_setup(code);
      if (res && res.success) {
        if (totpSetupPanel) totpSetupPanel.style.display = 'none';
        if (totpCodeInp) totpCodeInp.value = '';
        if (totpErrEl) totpErrEl.style.display = 'none';
        if (res.status) renderCompanionDeckStatus(res.status);
      } else if (totpErrEl) {
        totpErrEl.textContent = (res && res.error) || 'Invalid 6-digit code.';
        totpErrEl.style.display = 'block';
      }
    });
  }

  if (totpCancelBtn && totpCancelBtn.dataset.wired !== "true") {
    totpCancelBtn.dataset.wired = "true";
    totpCancelBtn.addEventListener("click", () => {
      if (totpSetupPanel) totpSetupPanel.style.display = 'none';
      if (totpCodeInp) totpCodeInp.value = '';
      if (totpErrEl) totpErrEl.style.display = 'none';
    });
  }

  if (totpDisableBtn && totpDisableBtn.dataset.wired !== "true") {
    totpDisableBtn.dataset.wired = "true";
    totpDisableBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.disable_companion_totp) return;
      const res = await window.pywebview.api.disable_companion_totp();
      if (totpSetupPanel) totpSetupPanel.style.display = 'none';
      if (res && res.status) renderCompanionDeckStatus(res.status);
    });
  }

  if (copyBtn && copyBtn.dataset.wired !== "true") {
    copyBtn.dataset.wired = "true";
    copyBtn.addEventListener("click", async () => {
      const urlInp = document.getElementById('companion-url-display');
      const val = urlInp ? urlInp.value : '';
      if (!val) return;
      try {
        await navigator.clipboard.writeText(val);
        copyBtn.textContent = 'Copied!';
        setTimeout(() => { copyBtn.textContent = 'Copy'; }, 1500);
      } catch (_) {}
    });
  }

  const fwBtn = document.getElementById('btn-companion-firewall');
  if (fwBtn && fwBtn.dataset.wired !== "true") {
    fwBtn.dataset.wired = "true";
    fwBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.allow_companion_firewall_port) return;
      const portVal = portInp ? parseInt(portInp.value, 10) : 8765;
      fwBtn.disabled = true;
      try {
        await window.pywebview.api.allow_companion_firewall_port(Number.isFinite(portVal) ? portVal : null);
        await loadCompanionDeckSettings();
      } finally {
        fwBtn.disabled = false;
      }
    });
  }
}

const VOICE_PACE_STOPS = ["relaxed", "natural", "brisk", "rapid"];
const VOICE_PACE_LABELS = {
  relaxed: "Relaxed",
  natural: "Natural",
  brisk: "Brisk",
  rapid: "Rapid",
};

function normalizeVoicePace(raw, defaultPace = "natural") {
  const fb = VOICE_PACE_STOPS.includes(defaultPace) ? defaultPace : "natural";
  if (raw === undefined || raw === null) return fb;
  if (typeof raw === "number" && Number.isFinite(raw)) {
    if (Number.isInteger(raw) && raw >= 0 && raw < VOICE_PACE_STOPS.length) {
      // Ambiguous integer 1 could be index 1 ("natural") or float speed 1.0 ("natural")
      return VOICE_PACE_STOPS[raw];
    }
    if (raw < 0.95) return "relaxed";
    if (raw < 1.10) return "natural";
    if (raw < 1.35) return "brisk";
    return "rapid";
  }
  const clean = String(raw).trim().toLowerCase();
  if (!clean) return fb;
  if (VOICE_PACE_STOPS.includes(clean)) return clean;
  if (["slow", "measured", "unhurried"].includes(clean)) return "relaxed";
  if (["fast", "energetic"].includes(clean)) return "brisk";
  if (clean === "default") return "natural";
  const parsed = Number(clean.replace(/x$/, ""));
  if (Number.isFinite(parsed)) {
    return normalizeVoicePace(parsed, fb);
  }
  return fb;
}

function voicePaceToIndex(pace) {
  const key = normalizeVoicePace(pace, "natural");
  const idx = VOICE_PACE_STOPS.indexOf(key);
  return idx >= 0 ? idx : 1;
}

function indexToVoicePace(idx) {
  const n = Math.round(Number(idx));
  if (!Number.isFinite(n)) return "natural";
  return VOICE_PACE_STOPS[Math.min(VOICE_PACE_STOPS.length - 1, Math.max(0, n))] || "natural";
}

function getVoicePaceFromUI(fallbackConfig) {
  const el = document.getElementById("input-tts-speed");
  if (el) {
    return indexToVoicePace(el.value);
  }
  const cfg = fallbackConfig || (typeof window !== "undefined" && window.App ? window.App.currentConfig : null) || {};
  const api = cfg.api || {};
  const raw = cfg.voice_pace !== undefined
    ? cfg.voice_pace
    : (api.voice_pace !== undefined
        ? api.voice_pace
        : (cfg.voice_playback_speed !== undefined ? cfg.voice_playback_speed : (api.voice_playback_speed ?? api.voice_speed ?? cfg.tts_speed ?? "natural")));
  return normalizeVoicePace(raw, "natural");
}

// Packing settings for Save:
function collectSettingsPayload() {
  const bootEl = document.getElementById('toggle-boot-startup');
  const minEl = document.getElementById('toggle-start-minimized');
  const autoUpdEl = document.getElementById('toggle-auto-check-updates');
  const tierVals = readTierEndpointsFromUI();
  const sttEl = document.getElementById('stt_endpoint') || 
                document.querySelector('select[name="stt_endpoint"]') || 
                document.getElementById('sttSelect') || 
                document.getElementById('select-stt-model');
  const voicePace = getVoicePaceFromUI();

  return {
    boot_on_startup: bootEl ? bootEl.checked : false,
    start_minimized: minEl ? minEl.checked : false,
    auto_check_updates: autoUpdEl ? autoUpdEl.checked : true,
    primary_model_endpoint: tierVals.primaryModelVal,
    tier1_fast_model: tierVals.primaryModelVal,
    tier2_moderate_model: tierVals.moderateModelVal,
    tier2_moderate_level: tierVals.modLevel,
    tier3_heavy_model: tierVals.heavyModelVal,
    tier2_heavy_model: tierVals.heavyModelVal,
    tier3_thinking_level: tierVals.heavyLevel,
    tier2_thinking_level: tierVals.heavyLevel,
    ttrpg_model_endpoint: tierVals.ttrpgModelVal,
    ttrpg_thinking_level: tierVals.ttrpgLevel,
    stt_model_endpoint: sttEl ? sttEl.value : 'gemini_live_audio',
    stt_endpoint: sttEl ? sttEl.value : 'gemini_live_audio',
    tts_model_endpoint: 'gemini_live',
    tts_endpoint: 'gemini_live',
    voice_pace: voicePace
  };
}

if (typeof window !== "undefined") {
  window.DEFAULT_CHAT_MODELS = DEFAULT_CHAT_MODELS;
  window.DEFAULT_MODERATE_MODELS = DEFAULT_MODERATE_MODELS;
  window.DEFAULT_HEAVY_MODELS = DEFAULT_HEAVY_MODELS;
  window.DEFAULT_TTRPG_MODELS = DEFAULT_TTRPG_MODELS;
  window.STATIC_TTS_ENGINES = STATIC_TTS_ENGINES;
  window.STATIC_STT_ENGINES = STATIC_TTS_ENGINES ? STATIC_STT_ENGINES : STATIC_STT_ENGINES;
  window.VOICE_PACE_STOPS = VOICE_PACE_STOPS;
  window.VOICE_PACE_LABELS = VOICE_PACE_LABELS;
  window.normalizeVoicePace = normalizeVoicePace;
  window.voicePaceToIndex = voicePaceToIndex;
  window.indexToVoicePace = indexToVoicePace;
  window.getVoicePaceFromUI = getVoicePaceFromUI;
  window.populateDropdown = populateDropdown;
  window.syncTierEndpointsToUI = syncTierEndpointsToUI;
  window.readTierEndpointsFromUI = readTierEndpointsFromUI;
  window.wireTierEndpointControls = wireTierEndpointControls;
  window.updateSettingsModelDropdowns = updateSettingsModelDropdowns;
  window.updateAllModelDropdowns = updateAllModelDropdowns;
  window.populateModelDropdowns = populateModelDropdowns;
  window.populateSelectOptions = populateSelectOptions;
  window.loadStartupSettings = loadStartupSettings;
  window.sortModelsChronologically = sortModelsChronologically;
  window.loadSettingsUI = loadSettingsUI;
  window.loadVoicesUI = loadVoicesUI;
  window.loadOAuthStatusUI = loadOAuthStatusUI;
  window.renderOAuthStatus = renderOAuthStatus;
  window.collectSettingsPayload = collectSettingsPayload;
  window.updateCompanionConnectedCount = updateCompanionConnectedCount;
  window.renderCompanionDeckStatus = renderCompanionDeckStatus;
  window.loadCompanionDeckSettings = loadCompanionDeckSettings;
  window.loadDriveSyncStatus = loadDriveSyncStatus;
  window.renderDriveSyncStatus = renderDriveSyncStatus;
  window.loadVrPresetsUI = loadVrPresetsUI;
  window.renderVrPresetsUI = renderVrPresetsUI;
  window.applyVrSettingsToSliders = applyVrSettingsToSliders;
  window.wireSettingsAccordions = wireSettingsAccordions;
}

// =========================================================================
// Cross-Device Sync (Google Drive) & VR HUD Presets / Steppers
// =========================================================================

let _lastDismissedDriveConflictKey = null;
let _activeDriveConflictKey = null;

function _buildDriveConflictKey(cd) {
  if (!cd || typeof cd !== 'object') return 'default_conflict';
  return JSON.stringify({
    ts: cd.cloud_last_sync_utc || '',
    dev: cd.cloud_device_id || '',
    local: Array.isArray(cd.local_changed_bundles) ? cd.local_changed_bundles : [],
    cloud: Array.isArray(cd.cloud_changed_bundles) ? cd.cloud_changed_bundles : [],
  });
}

function _formatBundleList(bundles) {
  const labels = {
    'portable_config.json': 'Settings',
    'user_memory.json': 'Memories',
    'game_profiles.json': 'Game Profiles',
    'ttrpg_campaigns.zip': 'TTRPG Campaigns',
    'custom_modules.zip': 'Custom Modules & Scripts',
  };
  if (!Array.isArray(bundles) || bundles.length === 0) return 'portable data';
  return bundles.map((b) => labels[b] || b).join(', ');
}

function renderDriveSyncStatus(status) {
  if (!status || typeof status !== 'object') return;
  const chkEnabled = document.getElementById('chkDriveSyncEnabled');
  const chkAuto = document.getElementById('chkDriveSyncAuto');
  const badge = document.getElementById('driveSyncDeviceBadge');
  const pill = document.getElementById('driveSyncStatusPill');
  const lastEl = document.getElementById('driveSyncLastTime');
  const banner = document.getElementById('driveSyncConflictBanner');
  const conflictMsg = document.getElementById('driveSyncConflictMessage');

  if (chkEnabled && typeof status.enabled === 'boolean') chkEnabled.checked = status.enabled;
  if (chkAuto && typeof status.auto_sync_on_startup === 'boolean') chkAuto.checked = status.auto_sync_on_startup;
  if (badge && status.device_name) badge.textContent = String(status.device_name).toUpperCase();

  const state = String(status.state || 'idle').toLowerCase();
  if (pill) {
    pill.textContent = state.toUpperCase();
    let pillCls = 'pending';
    if (state === 'idle' && status.connected && status.enabled) pillCls = 'done';
    else if (state === 'syncing') pillCls = 'in_progress';
    else if (state === 'conflict' || state === 'error') pillCls = 'failed';
    pill.className = `step-status-pill ${pillCls}`;
  }

  if (lastEl) {
    if (state === 'error' && status.last_error) {
      lastEl.textContent = `Error: ${status.last_error}`;
    } else if (!status.connected) {
      lastEl.textContent = 'Google account not signed in';
    } else if (status.last_sync_utc) {
      lastEl.textContent = `Last synced: ${status.last_sync_utc}`;
    } else {
      lastEl.textContent = 'Never synced';
    }
  }

  if (banner) {
    if (state === 'conflict') {
      banner.style.display = 'block';
      if (conflictMsg && status.conflict_details) {
        const cd = status.conflict_details;
        const remoteName = cd.cloud_device_name || 'Remote Device';
        const remoteTs = cd.cloud_last_sync_utc || 'unknown time';
        conflictMsg.textContent = `Both "${cd.local_device_name || 'this device'}" and "${remoteName}" (${remoteTs}) modified portable data since last sync. Choose which copy to keep:`;
      }
    } else {
      banner.style.display = 'none';
    }
  }

  const conflictModal = document.getElementById('modal-drive-sync-conflict');
  const modalMsg = document.getElementById('driveSyncConflictModalMsg');
  if (conflictModal) {
    if (state === 'conflict') {
      const cd = status.conflict_details || {};
      const conflictKey = _buildDriveConflictKey(cd);
      _activeDriveConflictKey = conflictKey;
      if (modalMsg) {
        const localName = cd.local_device_name || status.device_name || 'This Device';
        const remoteName = cd.cloud_device_name || 'Remote Device';
        const remoteTs = cd.cloud_last_sync_utc || 'unknown time';
        const localChanged = _formatBundleList(cd.local_changed_bundles);
        const cloudChanged = _formatBundleList(cd.cloud_changed_bundles);
        modalMsg.textContent = `Both "${localName}" (modified: ${localChanged}) and "${remoteName}" at ${remoteTs} (modified: ${cloudChanged}) have unsynced changes. Which copy would you like to keep?`;
      }
      if (_lastDismissedDriveConflictKey !== conflictKey) {
        conflictModal.classList.remove('hidden');
      }
    } else {
      _activeDriveConflictKey = null;
      _lastDismissedDriveConflictKey = null;
      conflictModal.classList.add('hidden');
    }
  }
}

async function loadDriveSyncStatus() {
  if (!window.pywebview?.api?.get_drive_sync_status) return;
  try {
    const st = await window.pywebview.api.get_drive_sync_status();
    renderDriveSyncStatus(st);
  } catch (e) {
    console.warn('Could not load Drive sync status:', e);
  }
}

function wireDriveSyncControls() {
  const chkEnabled = document.getElementById('chkDriveSyncEnabled');
  const chkAuto = document.getElementById('chkDriveSyncAuto');
  const btnNow = document.getElementById('btnDriveSyncNow');
  const btnLocal = document.getElementById('btnDriveSyncKeepLocal');
  const btnCloud = document.getElementById('btnDriveSyncKeepCloud');
  const conflictModal = document.getElementById('modal-drive-sync-conflict');
  const btnModalClose = document.getElementById('btnCloseDriveSyncConflictModal');
  const btnModalLater = document.getElementById('btnDriveSyncModalLater');
  const btnModalLocal = document.getElementById('btnDriveSyncModalKeepLocal');
  const btnModalCloud = document.getElementById('btnDriveSyncModalKeepCloud');

  const resolveConflict = async (choice) => {
    if (!window.pywebview?.api?.resolve_drive_sync_conflict) return;
    [btnLocal, btnCloud, btnModalLocal, btnModalCloud].forEach((b) => { if (b) b.disabled = true; });
    try {
      await window.pywebview.api.resolve_drive_sync_conflict(choice);
      if (conflictModal) conflictModal.classList.add('hidden');
      _lastDismissedDriveConflictKey = null;
      _activeDriveConflictKey = null;
      await loadDriveSyncStatus();
      if (choice === 'keep_cloud' && window.solenethApp && typeof window.solenethApp.loadSettings === 'function') {
        window.solenethApp.loadSettings();
      }
    } finally {
      [btnLocal, btnCloud, btnModalLocal, btnModalCloud].forEach((b) => { if (b) b.disabled = false; });
    }
  };

  const dismissModal = () => {
    if (_activeDriveConflictKey) {
      _lastDismissedDriveConflictKey = _activeDriveConflictKey;
    }
    if (conflictModal) conflictModal.classList.add('hidden');
  };

  const pushEnabled = async () => {
    if (!window.pywebview?.api?.set_drive_sync_enabled) return;
    const enabled = Boolean(chkEnabled?.checked);
    const autoSync = chkAuto ? Boolean(chkAuto.checked) : true;
    const st = await window.pywebview.api.set_drive_sync_enabled(enabled, autoSync);
    renderDriveSyncStatus(st);
    window.solenethUI?.showSettingsToast?.("✓ Sync setting saved");
  };

  if (chkEnabled && !chkEnabled.dataset.wiredSync) {
    chkEnabled.dataset.wiredSync = '1';
    chkEnabled.addEventListener('change', pushEnabled);
  }
  if (chkAuto && !chkAuto.dataset.wiredSync) {
    chkAuto.dataset.wiredSync = '1';
    chkAuto.addEventListener('change', pushEnabled);
  }
  if (btnNow && !btnNow.dataset.wiredSync) {
    btnNow.dataset.wiredSync = '1';
    btnNow.addEventListener('click', async () => {
      if (!window.pywebview?.api?.trigger_drive_sync_now) return;
      _lastDismissedDriveConflictKey = null;
      btnNow.disabled = true;
      btnNow.textContent = 'Syncing...';
      try {
        await window.pywebview.api.trigger_drive_sync_now();
        await loadDriveSyncStatus();
      } finally {
        btnNow.disabled = false;
        btnNow.textContent = '🔄 Sync Now';
      }
    });
  }
  if (btnLocal && !btnLocal.dataset.wiredSync) {
    btnLocal.dataset.wiredSync = '1';
    btnLocal.addEventListener('click', () => resolveConflict('keep_local'));
  }
  if (btnCloud && !btnCloud.dataset.wiredSync) {
    btnCloud.dataset.wiredSync = '1';
    btnCloud.addEventListener('click', () => resolveConflict('keep_cloud'));
  }
  if (btnModalClose && !btnModalClose.dataset.wiredSync) {
    btnModalClose.dataset.wiredSync = '1';
    btnModalClose.addEventListener('click', dismissModal);
  }
  if (btnModalLater && !btnModalLater.dataset.wiredSync) {
    btnModalLater.dataset.wiredSync = '1';
    btnModalLater.addEventListener('click', dismissModal);
  }
  if (btnModalLocal && !btnModalLocal.dataset.wiredSync) {
    btnModalLocal.dataset.wiredSync = '1';
    btnModalLocal.addEventListener('click', () => resolveConflict('keep_local'));
  }
  if (btnModalCloud && !btnModalCloud.dataset.wiredSync) {
    btnModalCloud.dataset.wiredSync = '1';
    btnModalCloud.addEventListener('click', () => resolveConflict('keep_cloud'));
  }
}

function renderVrPresetsUI(data) {
  if (!data || typeof data !== 'object') return;
  const badge = document.getElementById('vrProfileBadge');
  if (badge) {
    const hn = data.headset_name || 'Default HMD';
    const gid = data.game_id || 'default';
    badge.textContent = `Headset: ${hn} • Profile: ${gid}`;
  }
  const sel = document.getElementById('vrPresetSelect');
  if (sel && data.presets && typeof data.presets === 'object') {
    const names = Object.keys(data.presets);
    if (names.length > 0) {
      const prev = data.active_preset || sel.value;
      sel.innerHTML = '';
      names.forEach((n) => {
        const opt = document.createElement('option');
        opt.value = n;
        opt.textContent = n;
        sel.appendChild(opt);
      });
      if (prev && names.includes(prev)) sel.value = prev;
    }
  }
  const chkAuto = document.getElementById('chkVrPresetAutoSwitch');
  if (chkAuto && typeof data.vr_preset_auto_switch === 'boolean') {
    chkAuto.checked = data.vr_preset_auto_switch;
  }
}

function applyVrSettingsToSliders(data) {
  if (!data || typeof data !== 'object') return;
  renderVrPresetsUI(data);
  const fmtSignedM = (v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(2)} m`;
  const fmtDeg = (v) => `${v > 0 ? '+' : ''}${Math.round(Number(v))}°`;

  const setVal = (sliderId, dispId, val, fmtFn) => {
    if (val === undefined || val === null) return;
    const s = document.getElementById(sliderId);
    const d = document.getElementById(dispId);
    if (s) s.value = String(val);
    if (d && fmtFn) d.innerText = fmtFn(val);
  };

  const anchorSel = document.getElementById('vrHudAnchorSelect');
  if (anchorSel && data.vr_hud_anchor) anchorSel.value = data.vr_hud_anchor;
  const enabledChk = document.getElementById('vrHudEnabledCheck');
  if (enabledChk && typeof data.vr_hud_enabled === 'boolean') enabledChk.checked = data.vr_hud_enabled;

  if (data.vr_hud_offset_x !== undefined) setVal('vrHudOffsetXSlider', 'vrHudOffsetXVal', Number(data.vr_hud_offset_x).toFixed(2), fmtSignedM);
  if (data.vr_hud_offset_y !== undefined) setVal('vrHudOffsetYSlider', 'vrHudOffsetYVal', Number(data.vr_hud_offset_y).toFixed(2), fmtSignedM);
  if (data.vr_hud_depth !== undefined) setVal('vrHudDepthSlider', 'vrHudDepthVal', Number(data.vr_hud_depth).toFixed(2), (v) => `${Number(v).toFixed(2)} m`);
  if (data.vr_hud_scale !== undefined) setVal('vrHudScaleSlider', 'vrHudScaleVal', Number(data.vr_hud_scale).toFixed(2), (v) => `${Number(v).toFixed(2)}x`);
  if (data.vr_opacity !== undefined) {
    const pct = Math.round(Number(data.vr_opacity) * 100);
    setVal('vrHudOpacitySlider', 'vrHudOpacityVal', pct, (v) => `${v}%`);
  }
  if (data.vr_hud_curvature !== undefined) {
    const pct = Math.round(Number(data.vr_hud_curvature) * 100);
    setVal('vrHudCurvatureSlider', 'vrHudCurvatureVal', pct, (v) => `${v}%`);
  }
  if (data.vr_hud_yaw !== undefined) setVal('vrHudYawSlider', 'vrHudYawVal', Math.round(Number(data.vr_hud_yaw)), fmtDeg);
  if (data.vr_hud_pitch !== undefined) setVal('vrHudPitchSlider', 'vrHudPitchVal', Math.round(Number(data.vr_hud_pitch)), fmtDeg);
  if (data.vr_hud_roll !== undefined) setVal('vrHudRollSlider', 'vrHudRollVal', Math.round(Number(data.vr_hud_roll)), fmtDeg);
}

async function loadVrPresetsUI() {
  if (!window.pywebview?.api?.get_vr_presets) return;
  try {
    const res = await window.pywebview.api.get_vr_presets();
    renderVrPresetsUI(res);
  } catch (e) {
    console.warn('Could not load VR presets:', e);
  }
}

function wireVrHudControls() {
  const presetSel = document.getElementById('vrPresetSelect');
  const presetInp = document.getElementById('vrPresetNameInput');
  const btnSave = document.getElementById('btnSaveVrPreset');
  const btnDel = document.getElementById('btnDeleteVrPreset');
  const chkAuto = document.getElementById('chkVrPresetAutoSwitch');

  if (presetSel && !presetSel.dataset.wiredVr) {
    presetSel.dataset.wiredVr = '1';
    presetSel.addEventListener('change', async () => {
      if (!window.pywebview?.api?.apply_vr_preset) return;
      await window.pywebview.api.apply_vr_preset(presetSel.value);
    });
  }
  if (btnSave && !btnSave.dataset.wiredVr) {
    btnSave.dataset.wiredVr = '1';
    btnSave.addEventListener('click', async () => {
      if (!window.pywebview?.api?.save_vr_preset) return;
      const name = (presetInp?.value || presetSel?.value || '').trim();
      if (!name) return;
      const res = await window.pywebview.api.save_vr_preset(name);
      if (res && res.success) {
        if (presetInp) presetInp.value = '';
        await loadVrPresetsUI();
      }
    });
  }
  if (btnDel && !btnDel.dataset.wiredVr) {
    btnDel.dataset.wiredVr = '1';
    btnDel.addEventListener('click', async () => {
      if (!window.pywebview?.api?.delete_vr_preset || !presetSel?.value) return;
      await window.pywebview.api.delete_vr_preset(presetSel.value);
      await loadVrPresetsUI();
    });
  }
  if (chkAuto && !chkAuto.dataset.wiredVr) {
    chkAuto.dataset.wiredVr = '1';
    chkAuto.addEventListener('change', async () => {
      if (!window.pywebview?.api?.set_vr_preset_auto_switch) return;
      await window.pywebview.api.set_vr_preset_auto_switch(Boolean(chkAuto.checked));
    });
  }

  document.querySelectorAll('.vr-step-btn').forEach((btn) => {
    if (btn.dataset.wiredVrStep) return;
    btn.dataset.wiredVrStep = '1';
    btn.addEventListener('click', () => {
      const targetId = btn.dataset.target;
      const delta = parseFloat(btn.dataset.step || '0');
      const slider = targetId ? document.getElementById(targetId) : null;
      if (!slider || !Number.isFinite(delta)) return;
      const minV = parseFloat(slider.min);
      const maxV = parseFloat(slider.max);
      const curV = parseFloat(slider.value || '0');
      let nextV = curV + delta;
      if (Number.isFinite(minV)) nextV = Math.max(minV, nextV);
      if (Number.isFinite(maxV)) nextV = Math.min(maxV, nextV);
      const stepStr = String(slider.step || '1');
      const decimals = stepStr.includes('.') ? stepStr.split('.')[1].length : 0;
      slider.value = nextV.toFixed(decimals);
      slider.dispatchEvent(new Event('input', { bubbles: true }));
      slider.dispatchEvent(new Event('change', { bubbles: true }));
    });
  });
}

const SETTINGS_ACCORDION_STORAGE_KEY = 'soleneth_settings_accordions_v1';

function _readSettingsAccordionState() {
  try {
    const raw = window.localStorage?.getItem(SETTINGS_ACCORDION_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch (_) {
    return {};
  }
}

function _writeSettingsAccordionState(state) {
  try {
    window.localStorage?.setItem(SETTINGS_ACCORDION_STORAGE_KEY, JSON.stringify(state || {}));
  } catch (_) {
    // Ignore storage quota or private-mode errors
  }
}

function wireSettingsAccordions() {
  if (typeof document === 'undefined') return;
  const saved = _readSettingsAccordionState();
  const DEFAULT_OPEN_SECTIONS = new Set(['identity', 'pref_identity', 'acct_email']);

  const applySectionState = (el, isOpen) => {
    if (!el) return;
    el.classList.toggle('collapsed', !isOpen);
    const header = el.classList.contains('settings-nested-accordion')
      ? el.querySelector(':scope > .settings-nested-header')
      : el.querySelector(':scope > .card-header');
    if (header) {
      header.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    }
  };

  // Restore saved or default open/collapsed state for outer and nested accordions
  const sections = document.querySelectorAll('.settings-accordion[data-settings-section], .settings-nested-accordion[data-settings-section]');
  sections.forEach((sec) => {
    const key = sec.dataset.settingsSection;
    if (!key) return;
    let isOpen;
    if (Object.prototype.hasOwnProperty.call(saved, key)) {
      isOpen = Boolean(saved[key]);
    } else {
      isOpen = DEFAULT_OPEN_SECTIONS.has(key);
    }
    applySectionState(sec, isOpen);

    const header = sec.classList.contains('settings-nested-accordion')
      ? sec.querySelector(':scope > .settings-nested-header')
      : sec.querySelector(':scope > .card-header');
    if (header && !header.dataset.wiredAccordion) {
      header.dataset.wiredAccordion = '1';
      const toggleSection = () => {
        const nextOpen = sec.classList.contains('collapsed');
        applySectionState(sec, nextOpen);
        const st = _readSettingsAccordionState();
        st[key] = nextOpen;
        _writeSettingsAccordionState(st);
      };
      header.addEventListener('click', (e) => {
        if (e.target && e.target.closest('button, input, select, textarea, a, label')) return;
        toggleSection();
      });
      header.addEventListener('keydown', (e) => {
        if (e.target && e.target !== header && e.target.closest('button, input, select, textarea, a, label')) return;
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          toggleSection();
        }
      });
    }
  });

  const wireTabAccordionButtons = (tabId, expandBtnId, collapseBtnId, opts = {}) => {
    const root = document.getElementById(tabId) || document;
    const preserveCollapsedNestedIds = Array.isArray(opts.preserveCollapsedNestedIds)
      ? opts.preserveCollapsedNestedIds
      : [];

    const btnExpandAll = document.getElementById(expandBtnId);
    if (btnExpandAll && !btnExpandAll.dataset.wiredAccordion) {
      btnExpandAll.dataset.wiredAccordion = '1';
      btnExpandAll.addEventListener('click', () => {
        const st = _readSettingsAccordionState();
        root.querySelectorAll('.settings-accordion[data-settings-section]').forEach((sec) => {
          const key = sec.dataset.settingsSection;
          applySectionState(sec, true);
          if (key) st[key] = true;
        });
        // Keep nested accordions collapsed unless already open so double-collapse UX holds
        preserveCollapsedNestedIds.forEach((nestedId) => {
          const nested = document.getElementById(nestedId);
          if (nested && nested.classList.contains('collapsed') && nested.dataset.settingsSection) {
            st[nested.dataset.settingsSection] = false;
          }
        });
        _writeSettingsAccordionState(st);
      });
    }

    const btnCollapseAll = document.getElementById(collapseBtnId);
    if (btnCollapseAll && !btnCollapseAll.dataset.wiredAccordion) {
      btnCollapseAll.dataset.wiredAccordion = '1';
      btnCollapseAll.addEventListener('click', () => {
        const st = _readSettingsAccordionState();
        root.querySelectorAll('.settings-accordion[data-settings-section], .settings-nested-accordion[data-settings-section]').forEach((sec) => {
          const key = sec.dataset.settingsSection;
          applySectionState(sec, false);
          if (key) st[key] = false;
        });
        _writeSettingsAccordionState(st);
      });
    }
  };

  wireTabAccordionButtons('tab-settings', 'btnSettingsExpandAll', 'btnSettingsCollapseAll', {
    preserveCollapsedNestedIds: ['settings-vr-accordion'],
  });
  wireTabAccordionButtons('tab-preferences', 'btnPreferencesExpandAll', 'btnPreferencesCollapseAll');
  wireTabAccordionButtons('tab-accounts', 'btnAccountsExpandAll', 'btnAccountsCollapseAll');
}

// =========================================================================
// Inline Explanatory Image Cards, Lightbox & Quick Toggle Pills
// =========================================================================
let _activeLightboxImagePath = '';

window.buildChatImageCardHtml = function(item) {
  if (!item || !item.image_data_url) return '';
  const dataUrl = String(item.image_data_url).trim();
  if (!/^data:image\/(?:png|jpeg|jpg|webp|gif);base64,/i.test(dataUrl)) {
    return '';
  }
  const caption = escapeSettingsHtml(item.image_caption || item.content || 'Generated visual');
  const sizeBadge = escapeSettingsHtml(item.image_size || '1K');
  const openBtn = item.image_path
    ? `<button type="button" class="hud-btn-ghost sm btn-chat-img-open" title="Open original image file">Open</button>`
    : '';
  return `
    <div class="chat-image-card">
      <img class="chat-image-thumb" src="${dataUrl}" alt="${caption}" title="Click to enlarge" />
      <div class="chat-image-footer">
        <span class="chat-image-caption">${caption}</span>
        <div class="chat-image-meta">
          <span class="chat-image-badge">${sizeBadge}</span>
          ${openBtn}
        </div>
      </div>
    </div>
  `;
};

window.openChatImageLightbox = function(dataUrl, caption, filePath) {
  const modal = document.getElementById('modal-image-lightbox');
  const img = document.getElementById('imageLightboxImg');
  const capEl = document.getElementById('imageLightboxCaption');
  const openBtn = document.getElementById('btnImageLightboxOpenFile');
  if (!modal || !img) return;
  if (!/^data:image\/(?:png|jpeg|jpg|webp|gif);base64,/i.test(String(dataUrl || ''))) return;
  img.src = dataUrl;
  img.alt = caption || 'Generated visual';
  if (capEl) capEl.textContent = caption || 'Generated Visual';
  _activeLightboxImagePath = String(filePath || '');
  if (openBtn) openBtn.style.display = _activeLightboxImagePath ? 'inline-flex' : 'none';
  modal.classList.remove('hidden');
};

window.bindChatImageCardEvents = function(bubbleEl, item) {
  if (!bubbleEl || !item) return;
  const thumb = bubbleEl.querySelector('.chat-image-thumb');
  if (thumb) {
    thumb.addEventListener('click', () => {
      window.openChatImageLightbox(item.image_data_url, item.image_caption || item.content || '', item.image_path || '');
    });
  }
  const openBtn = bubbleEl.querySelector('.btn-chat-img-open');
  if (openBtn && item.image_path) {
    openBtn.addEventListener('click', async () => {
      try {
        if (window.pywebview?.api?.open_generated_image) {
          await window.pywebview.api.open_generated_image(item.image_path);
        }
      } catch (err) {
        console.warn('Failed opening generated image:', err);
      }
    });
  }
};

function initImagePreferencesAndLightbox() {
  const closeModal = () => {
    const modal = document.getElementById('modal-image-lightbox');
    if (modal) modal.classList.add('hidden');
  };
  const modal = document.getElementById('modal-image-lightbox');
  const closeBtn = document.getElementById('btnCloseImageLightbox');
  const openFileBtn = document.getElementById('btnImageLightboxOpenFile');
  if (closeBtn && !closeBtn.dataset.wiredImgLb) {
    closeBtn.dataset.wiredImgLb = '1';
    closeBtn.addEventListener('click', closeModal);
  }
  if (modal && !modal.dataset.wiredImgLb) {
    modal.dataset.wiredImgLb = '1';
    modal.addEventListener('click', (e) => {
      if (e.target === modal) closeModal();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !modal.classList.contains('hidden')) closeModal();
    });
  }
  if (openFileBtn && !openFileBtn.dataset.wiredImgLb) {
    openFileBtn.dataset.wiredImgLb = '1';
    openFileBtn.addEventListener('click', async () => {
      if (_activeLightboxImagePath && window.pywebview?.api?.open_generated_image) {
        try {
          await window.pywebview.api.open_generated_image(_activeLightboxImagePath);
        } catch (err) {
          console.warn('Failed opening image from lightbox:', err);
        }
      }
    });
  }

  const persistToggle = async (chatVal, docVal) => {
    window.syncImageTogglePills(chatVal, docVal);
    if (window.SolenethApp && window.SolenethApp.currentConfig) {
      if (typeof chatVal === 'boolean') window.SolenethApp.currentConfig.chat_images_enabled = chatVal;
      if (typeof docVal === 'boolean') window.SolenethApp.currentConfig.doc_images_enabled = docVal;
    }
    try {
      if (window.pywebview?.api?.set_image_preferences) {
        await window.pywebview.api.set_image_preferences(
          typeof chatVal === 'boolean' ? chatVal : null,
          typeof docVal === 'boolean' ? docVal : null
        );
      }
    } catch (err) {
      console.warn('Failed persisting image toggle preference:', err);
    }
  };

  ['chat-images-toggle', 'project-chat-images-toggle'].forEach(id => {
    const el = document.getElementById(id);
    if (el && !el.dataset.wiredQuickImg) {
      el.dataset.wiredQuickImg = '1';
      el.addEventListener('change', () => persistToggle(Boolean(el.checked), undefined));
    }
  });

  ['chat-doc-visuals-toggle', 'project-doc-visuals-toggle'].forEach(id => {
    const el = document.getElementById(id);
    if (el && !el.dataset.wiredQuickImg) {
      el.dataset.wiredQuickImg = '1';
      el.addEventListener('change', () => persistToggle(undefined, Boolean(el.checked)));
    }
  });
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initImagePreferencesAndLightbox);
  } else {
    initImagePreferencesAndLightbox();
  }
}

// =========================================================================
// STREAMING MUSIC & VIDEO ACCOUNTS (USER ACCOUNTS -> IN-APP PLAYER)
// =========================================================================
function _escapeStreamingHtml(str) {
  return String(str || '').replace(/[&<>"']/g, function(ch) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
  });
}

function _setStreamingStatusMsg(msg, isError) {
  const el = document.getElementById('streamingAccountsStatusMsg');
  if (!el) return;
  el.textContent = msg || '';
  el.style.color = isError ? 'var(--accent-rose, #f87171)' : 'var(--text-muted, #93a1b8)';
}

function _renderStreamingAccounts(data) {
  const listEl = document.getElementById('streamingServicesList');
  const defSel = document.getElementById('streamingDefaultServiceSelect');
  const radioChk = document.getElementById('chkStreamingRadioAudioOnly');
  if (defSel && data && data.default_service) {
    defSel.value = data.default_service;
  }
  if (radioChk && data) {
    radioChk.checked = data.radio_audio_only !== false;
  }
  if (!listEl) return;
  const services = (data && Array.isArray(data.services)) ? data.services : [];
  if (!services.length) {
    listEl.innerHTML = '<div class="input-hint">No streaming services available.</div>';
    return;
  }
  const brandHexRe = /^#[0-9a-fA-F]{6}$/;
  const renderSvcCard = (svc) => {
    const enabled = Boolean(svc.enabled);
    const badgeCls = enabled ? 'step-status-pill done' : 'step-status-pill pending';
    const badgeTxt = enabled ? 'In-App Active' : 'Browser Fallback';
    const safeColor = brandHexRe.test(String(svc.brand_color || '')) ? svc.brand_color : '#38bdf8';
    const discBtn = enabled
      ? `<button type="button" class="hud-btn-ghost sm btn-stream-disconnect" data-svc="${_escapeStreamingHtml(svc.key)}" style="color: var(--accent-rose, #f87171);">Disconnect</button>`
      : '';
    return `
      <div style="display: flex; flex-direction: column; justify-content: space-between; gap: 9px; background: var(--bg-panel); border: 1px solid var(--border-subtle); border-left: 3px solid ${safeColor}; border-radius: 8px; padding: 10px 12px;">
        <div style="display: flex; align-items: center; gap: 10px; min-width: 0;">
          <span style="width: 32px; height: 32px; border-radius: 7px; background: rgba(255, 255, 255, 0.08); border: 1px solid rgba(255, 255, 255, 0.14); display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; padding: 3px; overflow: hidden;">
            <img data-stream-brand-icon="1" src="${_escapeStreamingHtml(svc.icon_url || '')}" alt="" referrerpolicy="no-referrer" style="width: 100%; height: 100%; object-fit: contain; border-radius: 4px; display: block;" />
            <span style="display: none; width: 100%; height: 100%; border-radius: 4px; align-items: center; justify-content: center; font-size: 0.7rem; font-weight: 800; color: #fff; background: ${safeColor};">${_escapeStreamingHtml(svc.badge_text || svc.icon || '▶')}</span>
          </span>
          <div style="display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1;">
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; min-width: 0;">
              <strong style="color: var(--text-main); font-size: 0.86rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${_escapeStreamingHtml(svc.label)}</strong>
              <span class="${badgeCls}" style="font-size: 0.64rem; padding: 1px 6px; flex-shrink: 0;">${badgeTxt}</span>
            </div>
            <span class="input-hint" title="${_escapeStreamingHtml(svc.url)}" style="margin: 0; font-size: 0.69rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${_escapeStreamingHtml(svc.url)}</span>
          </div>
        </div>
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <label style="display: inline-flex; align-items: center; gap: 5px; cursor: pointer; font-size: 0.76rem; color: var(--text-secondary); user-select: none;">
            <input type="checkbox" class="chk-stream-enable" data-svc="${_escapeStreamingHtml(svc.key)}" ${enabled ? 'checked' : ''} style="accent-color: var(--win-accent); width: 15px; height: 15px; cursor: pointer;" />
            <span>In-App</span>
          </label>
          <button type="button" class="hud-btn-secondary sm btn-stream-signin" data-svc="${_escapeStreamingHtml(svc.key)}">${enabled ? 'Open / Sign In' : 'Connect'}</button>
          ${discBtn}
        </div>
      </div>
    `;
  };
  const musicServices = services.filter(s => s.media_kind === 'music');
  const videoServices = services.filter(s => s.media_kind !== 'music');
  listEl.innerHTML = `
    <div style="margin-bottom: 12px;">
      <div style="font-size: 0.74rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--text-muted); margin-bottom: 6px;">🎵 Music Services</div>
      <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 8px;">
        ${musicServices.map(renderSvcCard).join('')}
      </div>
    </div>
    <div>
      <div style="font-size: 0.74rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--text-muted); margin-bottom: 6px;">📺 Video &amp; Live TV Services</div>
      <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 8px;">
        ${videoServices.map(renderSvcCard).join('')}
      </div>
    </div>
  `;

  listEl.querySelectorAll('img[data-stream-brand-icon]').forEach(img => {
    const showFallback = () => {
      img.style.display = 'none';
      if (img.nextElementSibling) img.nextElementSibling.style.display = 'inline-flex';
    };
    img.addEventListener('error', showFallback);
    if (!img.getAttribute('src') || (img.complete && img.naturalWidth === 0)) {
      showFallback();
    }
  });

  listEl.querySelectorAll('.chk-stream-enable').forEach(chk => {
    chk.addEventListener('change', async () => {
      const key = chk.getAttribute('data-svc');
      if (!window.pywebview?.api?.set_streaming_service_enabled) return;
      try {
        const res = await window.pywebview.api.set_streaming_service_enabled(key, chk.checked);
        if (res && res.success) {
          _renderStreamingAccounts(res);
          _setStreamingStatusMsg(chk.checked ? 'Enabled in-app playback.' : 'Switched to browser fallback.', false);
        }
      } catch (e) {
        _setStreamingStatusMsg('Failed updating service state.', true);
      }
    });
  });

  listEl.querySelectorAll('.btn-stream-signin').forEach(btn => {
    btn.addEventListener('click', async () => {
      const key = btn.getAttribute('data-svc');
      if (!window.pywebview?.api?.open_streaming_service_signin) return;
      try {
        const res = await window.pywebview.api.open_streaming_service_signin(key);
        if (res && res.success) {
          _renderStreamingAccounts(res);
          _setStreamingStatusMsg(res.message || 'Sign-in window opened.', false);
        } else {
          _setStreamingStatusMsg((res && res.error) || 'Could not open sign-in window.', true);
        }
      } catch (e) {
        _setStreamingStatusMsg('Failed opening sign-in window.', true);
      }
    });
  });

  listEl.querySelectorAll('.btn-stream-disconnect').forEach(btn => {
    btn.addEventListener('click', async () => {
      const key = btn.getAttribute('data-svc');
      if (!window.pywebview?.api?.disconnect_streaming_service) return;
      try {
        const res = await window.pywebview.api.disconnect_streaming_service(key);
        if (res && res.success) {
          _renderStreamingAccounts(res);
          _setStreamingStatusMsg('Disconnected. Service will fall back to your web browser.', false);
        }
      } catch (e) {
        _setStreamingStatusMsg('Failed disconnecting service.', true);
      }
    });
  });
}

async function loadStreamingAccountsUI() {
  const defSel = document.getElementById('streamingDefaultServiceSelect');
  if (defSel && defSel.dataset.wired !== '1') {
    defSel.dataset.wired = '1';
    defSel.addEventListener('change', async () => {
      if (!window.pywebview?.api?.set_streaming_default_service) return;
      try {
        const res = await window.pywebview.api.set_streaming_default_service(defSel.value);
        if (res && res.success) {
          _renderStreamingAccounts(res);
          _setStreamingStatusMsg('Saved default music service.', false);
        }
      } catch (e) {
        _setStreamingStatusMsg('Failed saving default service.', true);
      }
    });
  }
  const radioChk = document.getElementById('chkStreamingRadioAudioOnly');
  if (radioChk && radioChk.dataset.wired !== '1') {
    radioChk.dataset.wired = '1';
    radioChk.addEventListener('change', async () => {
      if (!window.pywebview?.api?.set_streaming_radio_audio_only) return;
      try {
        const res = await window.pywebview.api.set_streaming_radio_audio_only(radioChk.checked);
        if (res && res.success) {
          _renderStreamingAccounts(res);
          _setStreamingStatusMsg(
            radioChk.checked
              ? 'Radio / Audio-Only Mode enabled (music videos skipped).'
              : 'Radio / Audio-Only Mode disabled.',
            false
          );
        }
      } catch (e) {
        _setStreamingStatusMsg('Failed saving Radio / Audio-Only preference.', true);
      }
    });
  }
  if (!window.pywebview?.api?.get_streaming_accounts_status) return;
  try {
    const res = await window.pywebview.api.get_streaming_accounts_status();
    if (res && res.success) {
      _renderStreamingAccounts(res);
    }
  } catch (e) {
    _setStreamingStatusMsg('Could not load streaming services.', true);
  }
}

if (typeof window !== 'undefined') {
  window.loadStreamingAccountsUI = loadStreamingAccountsUI;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    DEFAULT_CHAT_MODELS,
    DEFAULT_HEAVY_MODELS,
    STATIC_TTS_ENGINES,
    STATIC_STT_ENGINES,
    populateDropdown,
    updateSettingsModelDropdowns,
    updateAllModelDropdowns,
    populateModelDropdowns,
    populateSelectOptions,
    loadStartupSettings,
    sortModelsChronologically,
    loadSettingsUI,
    loadVoicesUI,
    collectSettingsPayload
  };
}

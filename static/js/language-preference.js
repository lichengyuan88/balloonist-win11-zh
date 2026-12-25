const languagePreference = (() => {
  // v1.2 中文版：换新 key 使旧版存过的英文偏好失效；
  // 无保存值时默认简体中文，不再跟随浏览器语言。
  // 只有用户主动点语言切换按钮时才会保存并切换到英文。
  const storageKey = "drawingOcrLanguageV2";

  function get() {
    try {
      const saved = window.localStorage.getItem(storageKey);
      if (saved === "zh" || saved === "en") {
        return saved;
      }
    } catch {}
    return "zh";
  }

  function save(language) {
    try {
      window.localStorage.setItem(storageKey, language === "en" ? "en" : "zh");
    } catch {}
  }

  return { get, save };
})();

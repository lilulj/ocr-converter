(function (root, factory) {
  const theme = factory();
  if (typeof module === 'object' && module.exports) module.exports = theme;
  else root.WorkbenchTheme = theme;
})(globalThis, function () {
  const labels = Object.freeze({
    classic: '经典浅色',
    sage: '松柏绿',
    sand: '暖砂',
    mist: '雾海蓝',
    lavender: '浅藤紫',
    rose: '浅胭脂',
    night: '墨蓝夜',
    graphite: '石墨黑',
    pine: '深杉绿',
    plum: '暮紫',
  });
  function normalize(value) {
    return typeof value === 'string' && Object.hasOwn(labels, value) ? value : 'classic';
  }
  async function loadPageTheme(api) {
    try {
      const response = await api?.getPreferences();
      if (response?.ok) document.body.dataset.workbenchTheme = normalize(response.preferences?.theme);
    } catch {
      // The page's classic theme stays active if the saved preferences are unavailable.
    }
  }
  return { labels, normalize, loadPageTheme };
});

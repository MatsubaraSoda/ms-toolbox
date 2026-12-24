/**
 * 消息区贴底跟随。
 * 内容增高（流式、公式异步排版、图片加载）与视口缩小（排队条、输入框增高）都不会触发 scroll 事件，
 * 因此按用户的滚动意图记录 pinned，再由 ResizeObserver 补滚。
 */
export function createAutoScroll(view: HTMLElement, content: HTMLElement) {
  let pinned = true;
  let lastTop = 0;
  /** pin() 到下一帧之间内容整体替换，期间的 scroll 事件不代表用户意图 */
  let settling = false;

  const follow = () => {
    // 设置页与消息页共用滚动容器
    if (!pinned || !content.isConnected) return;
    view.scrollTop = view.scrollHeight;
    lastTop = view.scrollTop;
  };

  view.addEventListener("scroll", () => {
    if (!content.isConnected) return;
    const top = view.scrollTop;
    if (view.scrollHeight - top - view.clientHeight < 48) pinned = true;
    // 只有向上滚动才算离开底部：补滚与事件派发之间内容可能又长高了
    else if (!settling && top < lastTop) pinned = false;
    lastTop = top;
  });
  // 展开折叠块是为了阅读它，不应随即被滚走
  content.addEventListener(
    "click",
    (event) => {
      const target = event.target as Element;
      // 标题栏内的按钮不展开折叠块
      if (target.closest("summary") && !target.closest("button")) pinned = false;
    },
    true
  );

  const observer = new ResizeObserver(follow);
  observer.observe(view);
  observer.observe(content);

  /** 切换会话或发送消息：重新贴底 */
  function pin(): void {
    pinned = true;
    settling = true;
    follow();
    // 丢弃上一个会话 / 视图遗留的滚动位置，否则异步 scroll 事件会误判为上滚
    lastTop = view.scrollTop;
    requestAnimationFrame(() => {
      follow();
      settling = false;
    });
  }

  return { pin };
}

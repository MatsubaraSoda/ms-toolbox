#define WINVER 0x0A00
#define _WIN32_WINNT 0x0A00
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX // 禁止 windows.h 定义 min/max 宏，避免与 C++ 标准库 std::clamp 等冲突

#include "window.hpp"
#include "renderer.hpp"

#include <algorithm> // for std::clamp
#include <cstddef>   // for std::size_t, std::ptrdiff_t
#include <cstdlib>   // for std::abs
#include <iostream>  // for std::cerr
#include <utility>   // for std::move
#include <windows.h>

// 保存转换后的 GDI BGRA 图像数据
static Image g_bgra_image;

// 运行时图片路径列表与当前展示下标（单图内存模式下列表为空）
static std::vector<std::string> g_image_paths;
static std::size_t g_current_index = 0;

// 维护窗口的缩放状态与鼠标交互状态
struct WindowState
{
    bool is_maximized = false;   // 当前是否处于最大化（铺满当前屏幕工作区）状态
    int max_width = 0;           // 最大化时的目标窗口宽度
    int max_height = 0;          // 最大化时的目标窗口高度
    int restore_center_x = 0;    // 最大化前记录的 1:1 窗口中心点 X 坐标（兼容最大化期间切图后双击居中还原）
    int restore_center_y = 0;    // 最大化前记录的 1:1 窗口中心点 Y 坐标

    bool is_mouse_down = false;  // 鼠标左键是否正处于按下状态
    bool is_dragging = false;    // 是否已经进入窗口拖拽移动状态
    POINT mouse_down_pos = {};   // 左键按下瞬间的屏幕绝对坐标（用于判断是否超过拖拽阈值）
    int drag_offset_x = 0;       // 鼠标光标相对于窗口左上角的水平偏移
    int drag_offset_y = 0;       // 鼠标光标相对于窗口左上角的垂直偏移

    int wheel_accum = 0;         // 滚轮滚动增量累加器（每满 WHEEL_DELTA = 120 触发一次切图）
};

static WindowState g_state;

// ============================================================================
// 窗口尺寸与状态切换动作
// ============================================================================

// 切换到最大化状态：铺满窗口当前所在显示器的工作区（自动避开任务栏）
static void maximize_window(HWND hwnd)
{
    // 1. 记录当前 1:1 窗口的中心点位置，以便后续双击时居中还原（即使最大化期间切换过不同尺寸图片也不偏移）
    RECT win_rc = {};
    GetWindowRect(hwnd, &win_rc);
    g_state.restore_center_x = win_rc.left + (win_rc.right - win_rc.left) / 2;
    g_state.restore_center_y = win_rc.top + (win_rc.bottom - win_rc.top) / 2;

    // 2. 获取当前窗口所在的显示器（双屏/多屏环境下自动识别当前屏幕）
    HMONITOR monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
    MONITORINFO mi = {};
    mi.cbSize = sizeof(MONITORINFO);
    GetMonitorInfoW(monitor, &mi);

    // 3. 使用 rcWork（扣除任务栏后的工作区）而非 rcMonitor（整块物理屏幕）
    const int work_x = mi.rcWork.left;
    const int work_y = mi.rcWork.top;
    const int work_w = mi.rcWork.right - mi.rcWork.left;
    const int work_h = mi.rcWork.bottom - mi.rcWork.top;

    // 4. 先更新状态（通知 on_window_pos_changing 门卫放行新的目标尺寸），再调整窗口
    g_state.is_maximized = true;
    g_state.max_width = work_w;
    g_state.max_height = work_h;

    SetWindowPos(
        hwnd, nullptr,
        work_x, work_y, work_w, work_h,
        SWP_NOZORDER | SWP_NOACTIVATE
    );
    InvalidateRect(hwnd, nullptr, FALSE);
}

// 还原到 1:1 物理像素大小，并移动到指定的屏幕坐标 (target_x, target_y)
static void restore_window(HWND hwnd, int target_x, int target_y)
{
    g_state.is_maximized = false;

    SetWindowPos(
        hwnd, nullptr,
        target_x, target_y,
        g_bgra_image.width, g_bgra_image.height,
        SWP_NOZORDER | SWP_NOACTIVATE
    );
    InvalidateRect(hwnd, nullptr, FALSE);
}

// 按方向（-1 为上一张，+1 为下一张）首尾循环切换图片，遇到损坏图片报错即剔除，并在 1:1 模式下保持窗口中心点不变
static void switch_image(HWND hwnd, int direction)
{
    // 单图模式、列表仅剩 <= 1 张图、或正按住左键拖拽窗口时，不触发切换
    if (g_image_paths.size() <= 1 || g_state.is_mouse_down)
    {
        return;
    }

    const std::size_t initial_count = g_image_paths.size();
    std::size_t candidate = (direction < 0)
        ? (g_current_index + initial_count - 1) % initial_count
        : (g_current_index + 1) % initial_count;

    Image next_rgba;

    // 每轮实时检查 g_image_paths.size()，遇到坏图立即剔除，天然保证循环必然终止
    while (g_image_paths.size() > 1)
    {
        if (candidate == g_current_index)
        {
            break;
        }

        Image loaded = load_image(g_image_paths[candidate]);
        if (loaded.width > 0 && loaded.height > 0 && !loaded.pixels.empty())
        {
            next_rgba = std::move(loaded);
            break;
        }

        std::cerr << "msv: 警告: 无法加载图片，已剔除: " << g_image_paths[candidate] << '\n';
        g_image_paths.erase(g_image_paths.begin() + static_cast<std::ptrdiff_t>(candidate));

        // 若被剔除的无效项位于当前图片之前，当前图片的实际下标同步前移 1 位
        if (candidate < g_current_index)
        {
            --g_current_index;
        }

        if (g_image_paths.size() <= 1)
        {
            break;
        }

        const std::size_t new_count = g_image_paths.size();
        if (direction < 0)
        {
            // 向前切换：取被删位置的前一项（若 candidate == 0 则回绕到新末尾）
            candidate = (candidate + new_count - 1) % new_count;
        }
        else
        {
            // 向后切换：原 candidate 后紧邻的一项已自动前移顶替到 candidate 位置（若刚删的是原末尾项则回绕到 0）
            candidate = candidate % new_count;
        }
    }

    if (next_rgba.pixels.empty())
    {
        return;
    }

    // 【顺序关键】：必须先更新 g_bgra_image，再调用 SetWindowPos，
    // 否则 on_window_pos_changing 尺寸门卫仍会按旧图宽高锁死窗口大小
    g_current_index = candidate;
    g_bgra_image = make_bgra_image(std::move(next_rgba));

    if (!g_state.is_maximized)
    {
        // 1:1 模式下：以当前窗口中心点为基准，重新计算新尺寸窗口的左上角坐标
        RECT win_rc = {};
        GetWindowRect(hwnd, &win_rc);
        const int center_x = win_rc.left + (win_rc.right - win_rc.left) / 2;
        const int center_y = win_rc.top + (win_rc.bottom - win_rc.top) / 2;
        const int new_x = center_x - g_bgra_image.width / 2;
        const int new_y = center_y - g_bgra_image.height / 2;

        SetWindowPos(
            hwnd, nullptr,
            new_x, new_y, g_bgra_image.width, g_bgra_image.height,
            SWP_NOZORDER | SWP_NOACTIVATE
        );
    }

    // 显式触发重绘（保证最大化下或两张 1:1 图片尺寸完全相同时也能立即刷新画面）
    InvalidateRect(hwnd, nullptr, FALSE);
}

// ============================================================================
// 窗口事件回调（类似前端 JS 的事件处理函数）
// ============================================================================

// 重绘事件：借出 HDC 画布，交由 renderer 模块完成绘制
static void on_paint(HWND hwnd)
{
    PAINTSTRUCT ps;
    HDC hdc = BeginPaint(hwnd, &ps);

    if (!g_state.is_maximized)
    {
        render_1to1(hdc, g_bgra_image);
    }
    else
    {
        RECT client_rc = {};
        GetClientRect(hwnd, &client_rc);
        const int client_w = client_rc.right - client_rc.left;
        const int client_h = client_rc.bottom - client_rc.top;
        render_contain(hdc, g_bgra_image, client_w, client_h);
    }

    EndPaint(hwnd, &ps);
}

// 鼠标左键双击：在“最大化铺满屏幕工作区”与“1:1 原始像素大小”之间切换
static void on_lbutton_dblclk(HWND hwnd)
{
    if (g_state.is_maximized)
    {
        const int target_x = g_state.restore_center_x - g_bgra_image.width / 2;
        const int target_y = g_state.restore_center_y - g_bgra_image.height / 2;
        restore_window(hwnd, target_x, target_y);
    }
    else
    {
        maximize_window(hwnd);
    }
}

// 鼠标左键按下：准备拖拽窗口
static void on_lbutton_down(HWND hwnd)
{
    GetCursorPos(&g_state.mouse_down_pos);
    g_state.is_mouse_down = true;
    SetCapture(hwnd); // 捕获鼠标，防止光标快速划出窗口边界时跟丢

    if (!g_state.is_maximized)
    {
        // 1:1 模式下：记录鼠标相对于窗口左上角的偏移，立即进入可拖拽状态
        RECT win_rc = {};
        GetWindowRect(hwnd, &win_rc);
        g_state.drag_offset_x = g_state.mouse_down_pos.x - win_rc.left;
        g_state.drag_offset_y = g_state.mouse_down_pos.y - win_rc.top;
        g_state.is_dragging = true;
    }
    else
    {
        // 最大化模式下：按下瞬间暂不立即还原（以免干扰双击的第二下点击），等待移动超过阈值再触发 Restore
        g_state.is_dragging = false;
    }
}

// 鼠标移动：处理窗口跟随拖拽，以及最大化下拖拽自动 Restore 到 1:1
static void on_mouse_move(HWND hwnd)
{
    if (!g_state.is_mouse_down)
    {
        return;
    }

    POINT cursor = {};
    GetCursorPos(&cursor);

    if (g_state.is_maximized)
    {
        // 判断鼠标按住移动的距离是否超过系统拖拽阈值（通常为 4 像素）
        const int dx = std::abs(cursor.x - g_state.mouse_down_pos.x);
        const int dy = std::abs(cursor.y - g_state.mouse_down_pos.y);
        if (dx >= GetSystemMetrics(SM_CXDRAG) || dy >= GetSystemMetrics(SM_CYDRAG))
        {
            // 按鼠标在最大化窗口中的相对比例换算抓取点，使还原后的 1:1 窗口自动吸附在光标下方
            RECT max_rc = {};
            GetWindowRect(hwnd, &max_rc);
            const int max_w = max_rc.right - max_rc.left;
            const int max_h = max_rc.bottom - max_rc.top;

            const double ratio_x = (max_w > 0)
                ? std::clamp(static_cast<double>(cursor.x - max_rc.left) / max_w, 0.0, 1.0)
                : 0.5;
            const double ratio_y = (max_h > 0)
                ? std::clamp(static_cast<double>(cursor.y - max_rc.top) / max_h, 0.0, 1.0)
                : 0.5;

            g_state.drag_offset_x = static_cast<int>(ratio_x * g_bgra_image.width);
            g_state.drag_offset_y = static_cast<int>(ratio_y * g_bgra_image.height);

            const int new_x = cursor.x - g_state.drag_offset_x;
            const int new_y = cursor.y - g_state.drag_offset_y;

            restore_window(hwnd, new_x, new_y);
            g_state.is_dragging = true;
        }
    }
    else if (g_state.is_dragging)
    {
        const int new_x = cursor.x - g_state.drag_offset_x;
        const int new_y = cursor.y - g_state.drag_offset_y;
        SetWindowPos(
            hwnd, nullptr,
            new_x, new_y, 0, 0,
            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        );
    }
}

// 鼠标左键松开：结束拖拽并释放鼠标捕获
static void on_lbutton_up()
{
    if (g_state.is_mouse_down)
    {
        g_state.is_mouse_down = false;
        g_state.is_dragging = false;
        ReleaseCapture();
    }
}

// 防御性处理：若拖拽途中因 Alt+Tab 切出等原因意外丢失鼠标捕获，及时复位拖拽状态
static void on_capture_changed()
{
    g_state.is_mouse_down = false;
    g_state.is_dragging = false;
}

// 鼠标滚轮滚动：向上滚（delta > 0）切换上一张，向下滚（delta < 0）切换下一张
static void on_mouse_wheel(HWND hwnd, WPARAM wParam)
{
    g_state.wheel_accum += GET_WHEEL_DELTA_WPARAM(wParam);

    while (g_state.wheel_accum >= WHEEL_DELTA)
    {
        g_state.wheel_accum -= WHEEL_DELTA;
        switch_image(hwnd, -1);
    }

    while (g_state.wheel_accum <= -WHEEL_DELTA)
    {
        g_state.wheel_accum += WHEEL_DELTA;
        switch_image(hwnd, +1);
    }
}

// 附加功能 1：因为没有标题栏和关闭按钮，允许按 ESC 键关闭程序
static void on_keydown(HWND hwnd, WPARAM key)
{
    if (key == VK_ESCAPE)
    {
        DestroyWindow(hwnd);
    }
}

// 附加功能 4：作为窗口尺寸的“总门卫”，锁死当前状态对应的目标像素大小
// （1:1 模式下锁死原图物理像素大小；最大化模式下锁死当前屏幕工作区大小）
static void on_window_pos_changing(LPARAM lParam)
{
    WINDOWPOS* pos = reinterpret_cast<WINDOWPOS*>(lParam);
    if ((pos->flags & SWP_NOSIZE) == 0)
    {
        if (g_state.is_maximized)
        {
            pos->cx = g_state.max_width;
            pos->cy = g_state.max_height;
        }
        else
        {
            pos->cx = g_bgra_image.width;
            pos->cy = g_bgra_image.height;
        }
    }
}

// ============================================================================
// 窗口过程：纯粹的“事件监听路由器”
// ============================================================================

static LRESULT CALLBACK WindowProc(HWND hwnd, UINT uMsg, WPARAM wParam, LPARAM lParam)
{
    switch (uMsg)
    {
    // 拦截系统默认背景擦除，由 on_paint 全权覆盖整个窗口，避免缩放切换时闪烁
    case WM_ERASEBKGND:        return 1;
    case WM_PAINT:             on_paint(hwnd);                 return 0;
    case WM_LBUTTONDBLCLK:     on_lbutton_dblclk(hwnd);        return 0;
    case WM_LBUTTONDOWN:       on_lbutton_down(hwnd);          return 0;
    case WM_MOUSEMOVE:         on_mouse_move(hwnd);            return 0;
    case WM_LBUTTONUP:         on_lbutton_up();                return 0;
    case WM_CAPTURECHANGED:    on_capture_changed();           return 0;
    case WM_MOUSEWHEEL:        on_mouse_wheel(hwnd, wParam);   return 0;
    case WM_KEYDOWN:           on_keydown(hwnd, wParam);       return 0;
    // 附加功能 3：跨不同缩放比例的显示器时，拦截系统通知，拒绝按 DPI 比例缩放窗口
    case WM_DPICHANGED:        return 0;
    case WM_WINDOWPOSCHANGING: on_window_pos_changing(lParam); return 0;
    case WM_DESTROY:           PostQuitMessage(0);             return 0;
    }

    return DefWindowProc(hwnd, uMsg, wParam, lParam);
}

// ============================================================================
// 窗口创建与消息循环入口
// ============================================================================

static int run_window_loop(const Image& initial_image)
{
    g_state = WindowState{};

    // 1. 开启 Win10/11 Per-Monitor V2 高 DPI 感知（实现像素级 1:1 清晰渲染，不模糊）
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);

    // 2. 交由 renderer 模块将通用的 RGBA 图像数据转换为 GDI 原生支持的 BGRA 格式
    g_bgra_image = make_bgra_image(initial_image);

    // 3. 自行获取当前程序的实例句柄（无需从 WinMain 传入）
    HINSTANCE hInstance = GetModuleHandleW(nullptr);

    // 4. 注册窗口类
    const wchar_t CLASS_NAME[] = L"msv";
    WNDCLASSW wc = {};
    // 【关键点】：CS_DBLCLKS 开启鼠标双击消息合成；CS_HREDRAW | CS_VREDRAW 确保窗口尺寸改变时重绘整个客户区
    wc.style = CS_DBLCLKS | CS_HREDRAW | CS_VREDRAW;
    wc.lpfnWndProc = WindowProc;
    wc.hInstance = hInstance;
    wc.lpszClassName = CLASS_NAME;
    wc.hCursor = LoadCursor(nullptr, IDC_ARROW); // 设置默认箭头光标，否则鼠标移上去会转圈
    RegisterClassW(&wc);

    // 5. 计算居中位置
    int screenWidth = GetSystemMetrics(SM_CXSCREEN);
    int screenHeight = GetSystemMetrics(SM_CYSCREEN);
    int winX = (screenWidth - g_bgra_image.width) / 2;
    int winY = (screenHeight - g_bgra_image.height) / 2;

    // 6. 创建无边框窗口
    // 【关键点】：使用 WS_POPUP 样式，没有任何标题栏和边框，初始窗口大小严格等于图片大小
    HWND hwnd = CreateWindowExW(
        0,
        CLASS_NAME,
        L"", // 无标题栏，不需要名字
        WS_POPUP,
        winX, winY, g_bgra_image.width, g_bgra_image.height,
        nullptr, nullptr, hInstance, nullptr
    );

    if (hwnd == nullptr)
    {
        std::cerr << "msv: 错误: 创建窗口失败。\n";
        return 1;
    }

    ShowWindow(hwnd, SW_SHOW);

    // 7. 标准消息循环
    MSG msg = {};
    while (GetMessage(&msg, nullptr, 0, 0) > 0)
    {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }

    return 0;
}

int show_window(const Image& image)
{
    // 防御性检查：避免图像为空导致创建出 0x0 看不见又关不掉的“幽灵窗口”
    if (image.width <= 0 || image.height <= 0 || image.pixels.empty())
    {
        std::cerr << "msv: 错误: 图像为空或无效，无法显示。\n";
        return 1;
    }

    g_image_paths.clear();
    g_current_index = 0;

    return run_window_loop(image);
}

int show_window(const std::vector<std::string>& image_paths)
{
    if (image_paths.empty())
    {
        std::cerr << "msv: 错误: 未提供有效的图片路径。\n";
        return 1;
    }

    g_image_paths = image_paths;
    g_current_index = 0;

    // 顺序寻找第一张能正常解码的有效图片作为初始画面，遇到无效路径立即报错并剔除
    Image first_image;
    for (std::size_t i = 0; i < g_image_paths.size(); )
    {
        Image loaded = load_image(g_image_paths[i]);
        if (loaded.width > 0 && loaded.height > 0 && !loaded.pixels.empty())
        {
            first_image = std::move(loaded);
            g_current_index = i;
            break;
        }

        std::cerr << "msv: 警告: 无法加载图片，已剔除: " << g_image_paths[i] << '\n';
        g_image_paths.erase(g_image_paths.begin() + static_cast<std::ptrdiff_t>(i));
        // erase 当前无效元素后，循环下标 i 不自增，防止漏检紧邻的下一项
    }

    if (first_image.pixels.empty())
    {
        g_image_paths.clear();
        g_current_index = 0;
        std::cerr << "msv: 错误: 所有图片均无法加载。\n";
        return 1;
    }

    return run_window_loop(first_image);
}

#define WINVER 0x0A00
#define _WIN32_WINNT 0x0A00
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX // 禁止 windows.h 定义 min/max 宏，避免与 C++ 标准库 std::min / std::clamp 冲突

#include "window.hpp"

#include <algorithm> // for std::min, std::clamp
#include <cstdlib>   // for std::abs
#include <utility>   // for std::swap
#include <windows.h>

// 仅在当前文件内部可见：保存转换后的 BGRA 图像数据，供 WM_PAINT 渲染使用
static Image g_bgra_image;

// 维护窗口的缩放状态与鼠标拖拽交互状态
struct WindowState
{
    bool is_maximized = false;   // 当前是否处于最大化（铺满当前屏幕工作区）状态
    int max_width = 0;           // 最大化时的目标窗口宽度
    int max_height = 0;          // 最大化时的目标窗口高度
    int restore_x = 0;           // 最大化前记录的 1:1 窗口左上角 X 坐标（用于双击还原归位）
    int restore_y = 0;           // 最大化前记录的 1:1 窗口左上角 Y 坐标

    bool is_mouse_down = false;  // 鼠标左键是否正处于按下状态
    bool is_dragging = false;    // 是否已经进入窗口拖拽移动状态
    POINT mouse_down_pos = {};   // 左键按下瞬间的屏幕绝对坐标（用于判断是否超过拖拽阈值）
    int drag_offset_x = 0;       // 鼠标光标相对于窗口左上角的水平偏移
    int drag_offset_y = 0;       // 鼠标光标相对于窗口左上角的垂直偏移
};

static WindowState g_state;

static void rgba_to_bgra(Image& img)
{
    for (std::size_t i = 0; i < img.pixels.size(); i += 4)
    {
        // 交换 R (idx + 0) 和 B (idx + 2)
        std::swap(img.pixels[i + 0], img.pixels[i + 2]);
    }
}

// 切换到最大化状态：铺满窗口当前所在显示器的工作区（自动避开任务栏）
static void maximize_window(HWND hwnd)
{
    // 1. 记录当前 1:1 窗口的位置，以便后续再次双击时还原归位
    RECT win_rc = {};
    GetWindowRect(hwnd, &win_rc);
    g_state.restore_x = win_rc.left;
    g_state.restore_y = win_rc.top;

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

    // 4. 先更新状态（通知 WM_WINDOWPOSCHANGING 门卫放行新的目标尺寸），再调整窗口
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

// 窗口过程函数
static LRESULT CALLBACK WindowProc(HWND hwnd, UINT uMsg, WPARAM wParam, LPARAM lParam)
{
    switch (uMsg)
    {
    // 拦截系统默认背景擦除，由 WM_PAINT 全权覆盖整个窗口，避免缩放切换时闪烁
    case WM_ERASEBKGND:
        return 1;

    case WM_PAINT:
    {
        PAINTSTRUCT ps;
        HDC hdc = BeginPaint(hwnd, &ps);

        // 1. 描述内存中的像素格式 (DIB: Device-Independent Bitmap)
        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = g_bgra_image.width;
        bmi.bmiHeader.biHeight = -g_bgra_image.height;      // 【关键点】：高度设为负数，表示数据是从上到下 (Top-Down) 排列的
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;                      // 每个像素 32 位 (4 字节)
        bmi.bmiHeader.biCompression = BI_RGB;               // 无压缩格式

        if (!g_state.is_maximized)
        {
            // 2A. [1:1 模式]：直接将内存中的 BGRA 字节数组按物理像素 1:1 渲染到窗口上
            SetDIBitsToDevice(
                hdc,
                0, 0,                                  // 目标窗口的起始坐标 (x, y)
                g_bgra_image.width,                    // 渲染宽度
                g_bgra_image.height,                   // 渲染高度
                0, 0,                                  // 源图像的起始坐标 (x, y)
                0,                                     // 起始扫描线
                g_bgra_image.height,                   // 扫描线数量
                g_bgra_image.pixels.data(),            // 【核心】：指向像素内存的指针
                &bmi,                                  // 像素格式描述
                DIB_RGB_COLORS                         // 使用直接的 RGB 颜色值
            );
        }
        else
        {
            // 2B. [最大化模式]：保持图片原始宽高比完整显示 (Contain)，铺不满的区域填充白色
            RECT client_rc = {};
            GetClientRect(hwnd, &client_rc);
            const int client_w = client_rc.right - client_rc.left;
            const int client_h = client_rc.bottom - client_rc.top;

            if (client_w > 0 && client_h > 0)
            {
                // 取水平与垂直缩放比例的较小值，确保整张图片内容 100% 可见且不变形
                const double scale_x = static_cast<double>(client_w) / g_bgra_image.width;
                const double scale_y = static_cast<double>(client_h) / g_bgra_image.height;
                const double scale = std::min(scale_x, scale_y);

                const int draw_w = std::clamp(static_cast<int>(g_bgra_image.width * scale + 0.5), 1, client_w);
                const int draw_h = std::clamp(static_cast<int>(g_bgra_image.height * scale + 0.5), 1, client_h);
                const int draw_x = (client_w - draw_w) / 2;
                const int draw_y = (client_h - draw_h) / 2;

                // 仅填充图片四周的留白边条（避免先整屏刷白再画图造成画面闪烁）
                HBRUSH white_brush = static_cast<HBRUSH>(GetStockObject(WHITE_BRUSH));
                if (draw_y > 0)
                {
                    RECT top_bar = { 0, 0, client_w, draw_y };
                    FillRect(hdc, &top_bar, white_brush);
                }
                if (draw_y + draw_h < client_h)
                {
                    RECT bottom_bar = { 0, draw_y + draw_h, client_w, client_h };
                    FillRect(hdc, &bottom_bar, white_brush);
                }
                if (draw_x > 0)
                {
                    RECT left_bar = { 0, draw_y, draw_x, draw_y + draw_h };
                    FillRect(hdc, &left_bar, white_brush);
                }
                if (draw_x + draw_w < client_w)
                {
                    RECT right_bar = { draw_x + draw_w, draw_y, client_w, draw_y + draw_h };
                    FillRect(hdc, &right_bar, white_brush);
                }

                // 开启 HALFTONE 高质量插值缩放模式（MSDN 规定设置后需配合 SetBrushOrgEx 重置原点）
                SetStretchBltMode(hdc, HALFTONE);
                SetBrushOrgEx(hdc, 0, 0, nullptr);

                StretchDIBits(
                    hdc,
                    draw_x, draw_y,                    // 目标窗口中的居中起始坐标
                    draw_w, draw_h,                    // 等比缩放后的目标宽高
                    0, 0,                              // 源图像起始坐标
                    g_bgra_image.width,                // 源图像完整宽度
                    g_bgra_image.height,               // 源图像完整高度
                    g_bgra_image.pixels.data(),
                    &bmi,
                    DIB_RGB_COLORS,
                    SRCCOPY
                );
            }
        }

        EndPaint(hwnd, &ps);
        return 0;
    }

    // 鼠标左键双击：在“最大化铺满屏幕工作区”与“1:1 原始像素大小”之间切换
    case WM_LBUTTONDBLCLK:
    {
        if (g_state.is_maximized)
        {
            restore_window(hwnd, g_state.restore_x, g_state.restore_y);
        }
        else
        {
            maximize_window(hwnd);
        }
        return 0;
    }

    // 鼠标左键按下：准备拖拽窗口
    case WM_LBUTTONDOWN:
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
        return 0;
    }

    // 鼠标移动：处理窗口跟随拖拽，以及最大化下拖拽自动 Restore 到 1:1
    case WM_MOUSEMOVE:
    {
        if (!g_state.is_mouse_down)
        {
            return 0;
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
        return 0;
    }

    // 鼠标左键松开：结束拖拽并释放鼠标捕获
    case WM_LBUTTONUP:
    {
        if (g_state.is_mouse_down)
        {
            g_state.is_mouse_down = false;
            g_state.is_dragging = false;
            ReleaseCapture();
        }
        return 0;
    }

    // 防御性处理：若拖拽途中因 Alt+Tab 切出等原因意外丢失鼠标捕获，及时复位拖拽状态
    case WM_CAPTURECHANGED:
    {
        g_state.is_mouse_down = false;
        g_state.is_dragging = false;
        return 0;
    }

    // 附加功能 1：因为没有标题栏和关闭按钮，允许按 ESC 键关闭程序
    case WM_KEYDOWN:
        if (wParam == VK_ESCAPE)
        {
            DestroyWindow(hwnd);
        }
        return 0;

    // 附加功能 3：跨不同缩放比例的显示器时，拦截系统通知，拒绝按 DPI 比例缩放窗口
    case WM_DPICHANGED:
        return 0;

    // 附加功能 4：作为窗口尺寸的“总门卫”，锁死当前状态对应的目标像素大小
    // （1:1 模式下锁死原图物理像素大小；最大化模式下锁死当前屏幕工作区大小）
    case WM_WINDOWPOSCHANGING:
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
        return 0;
    }

    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    }

    return DefWindowProc(hwnd, uMsg, wParam, lParam);
}

int show_window(const Image& image)
{
    // 0. 防御性检查：避免图片路径写错导致创建出 0x0 看不见又关不掉的“幽灵窗口”
    if (image.width <= 0 || image.height <= 0 || image.pixels.empty())
    {
        MessageBoxW(nullptr, L"图像为空或加载失败，请检查图片路径与格式。", L"加载失败", MB_OK | MB_ICONERROR);
        return 1;
    }

    g_state = WindowState{};

    // 1. 开启 Win10/11 Per-Monitor V2 高 DPI 感知（实现像素级 1:1 清晰渲染，不模糊）
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);

    // 2. 拷贝一份图像数据，并从通用的 RGBA 转为 GDI 原生支持的 BGRA
    g_bgra_image = image;
    rgba_to_bgra(g_bgra_image);

    // 3. 自行获取当前程序的实例句柄（无需从 WinMain 传入）
    HINSTANCE hInstance = GetModuleHandleW(nullptr);

    // 4. 注册窗口类
    const wchar_t CLASS_NAME[] = L"app";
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

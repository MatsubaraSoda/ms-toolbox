#define WINVER 0x0A00
#define _WIN32_WINNT 0x0A00
#define WIN32_LEAN_AND_MEAN

#include "window.hpp"

#include <utility> // for std::swap
#include <windows.h>

// 仅在当前文件内部可见：保存转换后的 BGRA 图像数据，供 WM_PAINT 渲染使用
static Image g_bgra_image;

static void rgba_to_bgra(Image& img)
{
    for (std::size_t i = 0; i < img.pixels.size(); i += 4)
    {
        // 交换 R (idx + 0) 和 B (idx + 2)
        std::swap(img.pixels[i + 0], img.pixels[i + 2]);
    }
}

// 窗口过程函数
static LRESULT CALLBACK WindowProc(HWND hwnd, UINT uMsg, WPARAM wParam, LPARAM lParam)
{
    switch (uMsg)
    {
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

        // 2. 直接将内存中的 BGRA 字节数组渲染到窗口的 HDC 上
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

        EndPaint(hwnd, &ps);
        return 0;
    }

    // 附加功能 1：因为没有标题栏和关闭按钮，允许按 ESC 键关闭程序
    case WM_KEYDOWN:
        if (wParam == VK_ESCAPE)
        {
            DestroyWindow(hwnd);
        }
        return 0;

    // 附加功能 2：欺骗 Windows 鼠标点击在标题栏上，从而支持鼠标左键随意拖动无边框窗口
    case WM_NCHITTEST:
    {
        LRESULT hit = DefWindowProc(hwnd, uMsg, wParam, lParam);
        if (hit == HTCLIENT) return HTCAPTION;
        return hit;
    }

    // 附加功能 3：跨不同缩放比例的显示器时，拦截系统通知，拒绝按 DPI 比例缩放窗口
    case WM_DPICHANGED:
        return 0;

    // 附加功能 4：作为窗口尺寸的“总门卫”，始终锁死 1:1 图片物理像素大小
    // （防止跨屏缩放、系统贴靠手势、或大图超过屏幕分辨率拖动时被系统强行改小裁切）
    case WM_WINDOWPOSCHANGING:
    {
        WINDOWPOS* pos = reinterpret_cast<WINDOWPOS*>(lParam);
        if ((pos->flags & SWP_NOSIZE) == 0)
        {
            pos->cx = g_bgra_image.width;
            pos->cy = g_bgra_image.height;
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
    // 【关键点】：使用 WS_POPUP 样式，没有任何标题栏和边框，窗口大小严格等于图片大小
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

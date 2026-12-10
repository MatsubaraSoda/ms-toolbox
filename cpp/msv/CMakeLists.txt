# ==============================================================================
# 常用构建与安装命令（PowerShell + Ninja）
#
# 1. 配置构建目录（首次构建、清理 build 后或切换编译选项时执行）：
#    cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$HOME/.local"
#
# 2. 编译可执行文件（日常修改代码后执行）：
#    cmake --build build
#
# 3. 安装到用户目录（部署到 ~/.local/bin/msv.exe）：
#    cmake --install build
# ==============================================================================

cmake_minimum_required(VERSION 3.20)

project(msv LANGUAGES CXX)

# 统一使用 C++17 标准，并禁用编译器非标准扩展（避免隐式依赖 GNU/MSVC 方言）
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# 不传 WIN32 参数，保持默认的 CONSOLE 控制台子系统：
# 使终端启动 msv 时能同步等待进程结束，并正常读写 stdin（管道输入）、stderr 与退出码
add_executable(msv
    src/main.cpp
    src/console.cpp
    src/image.cpp
    src/renderer.cpp
    src/window.cpp
)

# 将 third_party 加入头文件搜索路径，源码中可直接 #include "stb_image.h"
target_include_directories(msv PRIVATE third_party)

# 显式链接使用到的 Win32 系统库：
# - gdi32  : GDI 位图绘制与内存 DC 双缓冲
# - user32 : 窗口创建、消息循环与键盘/鼠标交互
# - shell32: CommandLineToArgvW 宽字符命令行参数解析
target_link_libraries(msv PRIVATE gdi32 user32 shell32)

if(MSVC)
    # 将 MSVC 的源字符集与执行字符集均设为 UTF-8，确保中文注释与字符串字面量不会乱码
    target_compile_options(msv PRIVATE "/utf-8")
endif()

# 安装规则：将编译出的 msv.exe 复制到 <CMAKE_INSTALL_PREFIX>/bin 目录下
install(TARGETS msv RUNTIME DESTINATION bin)

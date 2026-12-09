#include "image.hpp"
#include "window.hpp"

int main()
{
    // 1. 生成一张图片：宽 400，高 300，珊瑚橙色 (R:255, G:127, B:80, A:255)
    Image image = make_solid_image(400, 300, 255, 127, 80, 255);

    // 2. 将图片交给窗口模块渲染展示
    return show_window(image);
}

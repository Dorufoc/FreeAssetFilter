import React from 'react';

interface SvgIconProps {
  /** promo-studio/public/icons/ 下的 SVG 文件名（含 .svg） */
  name: string;
  size?: number;
  /** 若提供 color，则复刻 spk_replace_svg_colors 行为，按遮罩单色渲染；不提供则保留原彩 SVG */
  color?: string;
  opacity?: number;
  className?: string;
  style?: React.CSSProperties;
}

export const SvgIcon: React.FC<SvgIconProps> = ({
  name,
  size = 16,
  color,
  opacity = 1,
  className,
  style,
}) => {
  const url = `/icons/${encodeURIComponent(name)}`;

  if (color) {
    return (
      <span
        className={className}
        style={{
          display: 'inline-block',
          width: size,
          height: size,
          flexShrink: 0,
          backgroundColor: color,
          opacity,
          WebkitMaskImage: `url("${url}")`,
          maskImage: `url("${url}")`,
          WebkitMaskSize: 'contain',
          maskSize: 'contain',
          WebkitMaskRepeat: 'no-repeat',
          maskRepeat: 'no-repeat',
          WebkitMaskPosition: 'center',
          maskPosition: 'center',
          ...style,
        }}
      />
    );
  }

  return (
    <img
      src={url}
      alt=""
      draggable={false}
      className={className}
      style={{
        display: 'block',
        width: size,
        height: size,
        objectFit: 'contain',
        flexShrink: 0,
        opacity,
        ...style,
      }}
    />
  );
};

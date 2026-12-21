import React, { useCallback, useEffect, useRef, useState } from 'react';
import { CHAPTERS, getActiveChapter, TOTAL_DURATION } from './engine/timeline';
import { SopeekStage } from './scenes/SopeekStage';
import { PromoSoundEngine } from './audio/SoundEngine';

declare global {
  interface Window {
    __SOPEEK_PROMO__?: {
      duration: number;
      fps: number;
      seek: (t: number) => void;
      play: () => void;
      pause: () => void;
      setHud: (visible: boolean) => void;
      getTime: () => number;
    };
  }
}

const formatTime = (sec: number): string => {
  const s = Math.max(0, Math.min(TOTAL_DURATION, sec));
  const mm = Math.floor(s / 60);
  const ss = Math.floor(s % 60);
  const tenths = Math.floor((s - Math.floor(s)) * 10);
  return `${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}.${tenths}`;
};

export const App: React.FC = () => {
  return <PromoStudioApp />;
};

const PromoStudioApp: React.FC = () => {
  const [time, setTime] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(true);
  const [speed, setSpeed] = useState<number>(1);
  const [muted, setMuted] = useState<boolean>(false);
  const [hudVisible, setHudVisible] = useState<boolean>(true);
  const [audioUnlocked, setAudioUnlocked] = useState<boolean>(false);
  const [stageScale, setStageScale] = useState<number>(0.6);

  const timeRef = useRef<number>(0);
  const playingRef = useRef<boolean>(true);
  const speedRef = useRef<number>(1);
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const scrubberRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef<boolean>(false);
  const soundRef = useRef<PromoSoundEngine | null>(null);

  if (!soundRef.current) {
    soundRef.current = new PromoSoundEngine();
  }

  playingRef.current = playing;
  speedRef.current = speed;

  // 自适应等比缩放 1920×1080 舞台
  useEffect(() => {
    const updateScale = () => {
      const el = viewportRef.current;
      if (!el) return;
      const padX = hudVisible ? 40 : 0;
      const padY = hudVisible ? 26 : 0;
      const availW = Math.max(320, el.clientWidth - padX);
      const availH = Math.max(180, el.clientHeight - padY);
      setStageScale(Math.min(availW / 1920, availH / 1080));
    };
    updateScale();
    const ro = new ResizeObserver(updateScale);
    if (viewportRef.current) ro.observe(viewportRef.current);
    window.addEventListener('resize', updateScale);
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', updateScale);
    };
  }, [hudVisible]);

  const seekTo = useCallback((nextTime: number) => {
    const clamped = Math.max(0, Math.min(TOTAL_DURATION, nextTime));
    timeRef.current = clamped;
    setTime(clamped);
    soundRef.current?.resetAt(clamped);
  }, []);

  // 主 60fps 播放循环
  useEffect(() => {
    let rafId = 0;
    let lastTs = performance.now();

    const loop = (now: number) => {
      const dt = Math.min(1 / 30, Math.max(0, (now - lastTs) / 1000));
      lastTs = now;

      if (playingRef.current && !draggingRef.current) {
        let next = timeRef.current + dt * speedRef.current;
        if (next >= TOTAL_DURATION) {
          next = 0;
          soundRef.current?.resetAt(0);
        }
        timeRef.current = next;
        setTime(next);
        if (audioUnlocked) {
          soundRef.current?.tick(next, true);
        }
      }
      rafId = requestAnimationFrame(loop);
    };

    rafId = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(rafId);
  }, [audioUnlocked]);

  // 暴露确定性控制接口给后续 60fps MP4 渲染器
  useEffect(() => {
    window.__SOPEEK_PROMO__ = {
      duration: TOTAL_DURATION,
      fps: 60,
      seek: (t: number) => {
        playingRef.current = false;
        setPlaying(false);
        seekTo(t);
      },
      play: () => {
        playingRef.current = true;
        setPlaying(true);
      },
      pause: () => {
        playingRef.current = false;
        setPlaying(false);
      },
      setHud: (visible: boolean) => setHudVisible(visible),
      getTime: () => timeRef.current,
    };
    return () => {
      delete window.__SOPEEK_PROMO__;
    };
  }, [seekTo]);

  // 键盘快捷键：Space 播放/暂停，←/→ 微调进度，M 静音，H 隐藏控制栏，F 全屏
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.code === 'Space') {
        e.preventDefault();
        setAudioUnlocked(true);
        setPlaying((p) => !p);
      } else if (e.code === 'ArrowRight') {
        e.preventDefault();
        seekTo(timeRef.current + 1.0);
      } else if (e.code === 'ArrowLeft') {
        e.preventDefault();
        seekTo(timeRef.current - 1.0);
      } else if (e.key.toLowerCase() === 'm') {
        setMuted((m) => {
          soundRef.current?.setMuted(!m);
          return !m;
        });
      } else if (e.key.toLowerCase() === 'h') {
        setHudVisible((v) => !v);
      } else if (e.key.toLowerCase() === 'f') {
        if (!document.fullscreenElement) {
          void document.documentElement.requestFullscreen?.();
        } else {
          void document.exitFullscreen?.();
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [seekTo]);

  const handleScrubPointer = (clientX: number) => {
    const el = scrubberRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    seekTo(ratio * TOTAL_DURATION);
  };

  const togglePlay = () => {
    setAudioUnlocked(true);
    setPlaying((p) => {
      const next = !p;
      if (next) soundRef.current?.resetAt(timeRef.current);
      return next;
    });
  };

  const toggleMute = () => {
    setAudioUnlocked(true);
    setMuted((m) => {
      const next = !m;
      soundRef.current?.setMuted(next);
      return next;
    });
  };

  const activeChapter = getActiveChapter(time);
  const progressPct = (time / TOTAL_DURATION) * 100;

  return (
    <div
      className="studio-shell"
      onPointerMove={(e) => {
        if (draggingRef.current) handleScrubPointer(e.clientX);
      }}
      onPointerUp={() => {
        draggingRef.current = false;
      }}
    >
      {/* 16:9 影院主视口 */}
      <div
        ref={viewportRef}
        className={`viewport-area ${hudVisible ? '' : 'clean-mode'}`}
        onClick={() => {
          if (!audioUnlocked) setAudioUnlocked(true);
        }}
      >
        <div
          className="stage-frame"
          style={{
            width: Math.round(1920 * stageScale),
            height: Math.round(1080 * stageScale),
          }}
        >
          <div
            style={{
              width: 1920,
              height: 1080,
              transform: `scale(${stageScale})`,
              transformOrigin: 'top left',
            }}
          >
            <SopeekStage time={time} />
          </div>
        </div>

        {/* 纯净模式下的右上轻提示 */}
        {!hudVisible && (
          <button
            className="ctrl-btn"
            style={{
              position: 'absolute',
              top: 16,
              right: 16,
              opacity: 0.45,
            }}
            onClick={() => setHudVisible(true)}
          >
            显示控制栏 (H)
          </button>
        )}
      </div>

      {/* 导演级交互时间轴与七幕快速跳转控制台 */}
      {hudVisible && (
        <div className="hud-bar">
          {/* 七幕分镜快捷定位 */}
          <div className="chapter-strip">
            {CHAPTERS.map((ch) => {
              const isAct = ch.id === activeChapter.id;
              return (
                <button
                  key={ch.id}
                  className={`chapter-btn ${isAct ? 'active' : ''}`}
                  onClick={() => {
                    setAudioUnlocked(true);
                    seekTo(ch.start + 0.05);
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span style={{ fontSize: 11, fontWeight: 700, color: isAct ? '#67e8f9' : '#3a9dcb' }}>
                      {ch.index} · {formatTime(ch.start).slice(0, 5)}
                    </span>
                    <span style={{ fontSize: 12.5, fontWeight: 700 }}>{ch.title}</span>
                  </div>
                  <div
                    style={{
                      fontSize: 10.5,
                      opacity: 0.68,
                      whiteSpace: 'nowrap',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                    }}
                  >
                    {ch.subtitle}
                  </div>
                </button>
              );
            })}
          </div>

          {/* 进度条（带七幕节点刻度） */}
          <div
            ref={scrubberRef}
            className="scrubber-wrap"
            onPointerDown={(e) => {
              setAudioUnlocked(true);
              draggingRef.current = true;
              handleScrubPointer(e.clientX);
            }}
          >
            <div className="scrubber-track">
              <div className="scrubber-fill" style={{ width: `${progressPct}%` }} />
              {CHAPTERS.slice(1).map((ch) => (
                <div
                  key={ch.id}
                  style={{
                    position: 'absolute',
                    left: `${(ch.start / TOTAL_DURATION) * 100}%`,
                    top: -2,
                    width: 2,
                    height: 9,
                    background: 'rgba(255,255,255,0.42)',
                    borderRadius: 1,
                  }}
                />
              ))}
              <div className="scrubber-thumb" style={{ left: `${progressPct}%` }} />
            </div>
          </div>

          {/* 播放、倍速、声音与纯净影院按钮行 */}
          <div className="controls-row">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <button className="ctrl-btn primary" onClick={togglePlay}>
                {playing ? '⏸ 暂停' : '▶ 播放'}
              </button>
              <button className="ctrl-btn" onClick={() => seekTo(0)}>
                ↺ 重播
              </button>
              <div
                style={{
                  fontFamily: '"Cascadia Mono", Consolas, monospace',
                  fontSize: 13,
                  color: '#bae6fd',
                  padding: '0 8px',
                }}
              >
                {formatTime(time)} <span style={{ opacity: 0.45 }}>/ 01:00.0</span>
              </div>
              <span style={{ fontSize: 12, color: 'rgba(226,241,250,0.62)' }}>
                当前幕：{activeChapter.index} {activeChapter.title}
              </span>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <div style={{ display: 'flex', gap: 4 }}>
                {[0.5, 1, 1.5].map((sp) => (
                  <button
                    key={sp}
                    className="ctrl-btn"
                    style={{
                      padding: '0 9px',
                      borderColor: speed === sp ? '#67e8f9' : undefined,
                      background: speed === sp ? 'rgba(58,157,203,0.28)' : undefined,
                    }}
                    onClick={() => setSpeed(sp)}
                  >
                    {sp}×
                  </button>
                ))}
              </div>
              <button className="ctrl-btn" onClick={toggleMute}>
                {!audioUnlocked
                  ? '🔇 点击开启合成配乐'
                  : muted
                  ? '🔇 静音'
                  : '🔊 科技氛围配乐已开启'}
              </button>
              <button className="ctrl-btn" onClick={() => setHudVisible(false)}>
                纯净影院 (H)
              </button>
              <button
                className="ctrl-btn"
                onClick={() => {
                  if (!document.fullscreenElement) {
                    void document.documentElement.requestFullscreen?.();
                  } else {
                    void document.exitFullscreen?.();
                  }
                }}
              >
                全屏 (F)
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

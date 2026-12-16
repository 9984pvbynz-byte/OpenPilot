import assert from 'node:assert/strict'

// Wait for two still paints, including transitions triggered by a prior animation.
// Ignore persistent indicators. Never pause or fast-forward the UI under test.
export async function waitForMotion(read) {
  const settled = await read(`new Promise(resolve => {
    let frame, still = 0
    const timer = setTimeout(() => { cancelAnimationFrame(frame); resolve(false) }, 2000)
    function sample() {
      const moving = document.getAnimations().some(animation =>
        animation.playState === 'running' && animation.playbackRate !== 0 &&
        Number.isFinite(animation.effect?.getComputedTiming().endTime))
      still = moving ? 0 : still + 1
      if (still < 2) frame = requestAnimationFrame(sample)
      else { clearTimeout(timer); resolve(true) }
    }
    frame = requestAnimationFrame(sample)
  })`)
  assert.ok(settled, 'UI motion did not settle within 2 s')
}

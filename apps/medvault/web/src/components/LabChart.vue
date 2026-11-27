<script setup lang="ts">
import Chart from 'chart.js/auto'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { isAbnormal, type LabSeries } from '@/api'

// One test over time, with the reference range drawn as a shaded band.
const props = defineProps<{ series: LabSeries }>()
const canvas = ref<HTMLCanvasElement>()
let chart: Chart | undefined

function render() {
  chart?.destroy()
  if (!canvas.value) return
  const s = props.series
  const pts = s.points.filter((p) => p.value != null)
  const last = pts[pts.length - 1]
  const css = getComputedStyle(document.documentElement)
  const accent = css.getPropertyValue('--accent').trim()
  const danger = css.getPropertyValue('--danger').trim()
  const band = css.getPropertyValue('--band').trim()
  const datasets: any[] = [
    {
      label: s.name,
      data: pts.map((p) => p.value),
      borderColor: accent,
      backgroundColor: accent,
      pointBackgroundColor: pts.map((p) => (isAbnormal(p.flag) ? danger : accent)),
      pointRadius: 4,
      tension: 0.2,
    },
  ]
  if (last?.refHigh != null) {
    datasets.push({ label: 'high', data: pts.map((p) => p.refHigh ?? last.refHigh), borderWidth: 0, pointRadius: 0, fill: false })
    datasets.push({
      label: 'low',
      data: pts.map((p) => p.refLow ?? last.refLow ?? 0),
      borderWidth: 0,
      pointRadius: 0,
      fill: '-1',
      backgroundColor: band,
    })
  }
  chart = new Chart(canvas.value, {
    type: 'line',
    data: { labels: pts.map((p) => p.date ?? '?'), datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: {
        legend: { display: false },
        tooltip: { filter: (i) => i.datasetIndex === 0, callbacks: { label: (c) => `${c.parsed.y} ${s.unit ?? ''}` } },
      },
      scales: { y: { title: { display: !!s.unit, text: s.unit ?? '' } } },
    },
  })
}

onMounted(render)
watch(() => props.series, render)
onBeforeUnmount(() => chart?.destroy())
</script>

<template>
  <div class="lab-chart"><canvas ref="canvas"></canvas></div>
</template>

(function initNepalTrafficSimulation() {
  'use strict';

  const SIZE = 540;
  const CENTER = 270;
  const ROAD_W = 116;
  const HALF_R = ROAD_W / 2;
  const STOP_OFFSET = 76;
  const STOP_S = CENTER - STOP_OFFSET;
  const CLEAR_S = CENTER + STOP_OFFSET;
  const EXIT_S = SIZE + 48;

  const TURN_ENTRY_S = CENTER - HALF_R;
  const TURN_RADIUS = HALF_R - 41;
  const TURN_ARC_LEN = (Math.PI / 2) * TURN_RADIUS;

  const T_MIN = 10.0;
  const T_MAX = 60.0;
  const K_PCU = 1.8;
  const YELLOW_TIME = 3.0;
  const ALL_RED_TIME = 1.0;
  const EMERGENCY_YELLOW_TIME = 2.0;

  const FUEL_PRICE_NPR_PER_L = 170.0;
  const CO2_KG_PER_L = 2.31;

  const VEHICLE_SPECS = {
    motorcycle: {
      pcu: 0.5,
      length: 14,
      width: 6.5,
      maxSpeed: 102,
      maxAccel: 66,
      comfortDecel: 85,
      minGap: 5.5,
      timeHeadway: 0.42,
      reactionSec: 0.22,
      idleFuelLph: 0.18,
      colors: ['#60a5fa', '#93c5fd', '#3b82f6'],
    },
    car: {
      pcu: 1.0,
      length: 23,
      width: 11.5,
      maxSpeed: 86,
      maxAccel: 46,
      comfortDecel: 72,
      minGap: 9.0,
      timeHeadway: 0.62,
      reactionSec: 0.36,
      idleFuelLph: 0.70,
      colors: ['#e5e7eb', '#d1d5db', '#9ca3af', '#cbd5e1'],
    },
    bus: {
      pcu: 2.5,
      length: 37,
      width: 13.5,
      maxSpeed: 64,
      maxAccel: 28,
      comfortDecel: 54,
      minGap: 11.0,
      timeHeadway: 0.85,
      reactionSec: 0.52,
      idleFuelLph: 1.50,
      colors: ['#eab308', '#d97706', '#f59e0b'],
    },
    truck: {
      pcu: 2.5,
      length: 34,
      width: 13.5,
      maxSpeed: 60,
      maxAccel: 25,
      comfortDecel: 50,
      minGap: 11.0,
      timeHeadway: 0.90,
      reactionSec: 0.56,
      idleFuelLph: 1.50,
      colors: ['#dc2626', '#ef4444', '#b91c1c'],
    },
    ambulance: {
      pcu: 1.5,
      length: 28,
      width: 12.5,
      maxSpeed: 116,
      maxAccel: 76,
      comfortDecel: 92,
      minGap: 8.5,
      timeHeadway: 0.45,
      reactionSec: 0.14,
      idleFuelLph: 0.90,
      colors: ['#ffffff'],
    },
  };

  const SCENARIOS = {
    morning_rush: { N: 44, S: 38, E: 10, W: 10 },
    asymmetric_ew: { N: 8, S: 8, E: 46, W: 40 },
    balanced: { N: 22, S: 22, E: 22, W: 22 },
  };

  const DIRECTIONS = ['N', 'S', 'E', 'W'];

  function createMulberry32(seed) {
    let a = seed >>> 0;
    return function nextRandom() {
      a |= 0;
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function clip(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function isAxisNS(dir) {
    return dir === 'N' || dir === 'S';
  }

  function evalQuadBezier(p0, p1, p2, t) {
    const u = 1 - t;
    const x = u * u * p0.x + 2 * u * t * p1.x + t * t * p2.x;
    const y = u * u * p0.y + 2 * u * t * p1.y + t * t * p2.y;
    const dx = 2 * u * (p1.x - p0.x) + 2 * t * (p2.x - p1.x);
    const dy = 2 * u * (p1.y - p0.y) + 2 * t * (p2.y - p1.y);
    return { x, y, angle: Math.atan2(dy, dx) };
  }

  function laneToWorld(dir, lane, s, turn, lateral) {
    const outer = 41;
    const inner = 17;
    const offset = (lane === 0 ? outer : inner) + (lateral || 0);

    if (turn === 'left' && lane === 0 && s > TURN_ENTRY_S) {
      const intoTurn = s - TURN_ENTRY_S;
      const curves = {
        N: {
          p0: { x: CENTER + outer, y: CENTER - HALF_R },
          p1: { x: CENTER + outer, y: CENTER - outer },
          p2: { x: CENTER + HALF_R, y: CENTER - outer },
          exitDir: { dx: 1, dy: 0, angle: 0 },
        },
        S: {
          p0: { x: CENTER - outer, y: CENTER + HALF_R },
          p1: { x: CENTER - outer, y: CENTER + outer },
          p2: { x: CENTER - HALF_R, y: CENTER + outer },
          exitDir: { dx: -1, dy: 0, angle: Math.PI },
        },
        W: {
          p0: { x: CENTER - HALF_R, y: CENTER - outer },
          p1: { x: CENTER - outer, y: CENTER - outer },
          p2: { x: CENTER - outer, y: CENTER - HALF_R },
          exitDir: { dx: 0, dy: -1, angle: -Math.PI / 2 },
        },
        E: {
          p0: { x: CENTER + HALF_R, y: CENTER + outer },
          p1: { x: CENTER + outer, y: CENTER + outer },
          p2: { x: CENTER + outer, y: CENTER + HALF_R },
          exitDir: { dx: 0, dy: 1, angle: Math.PI / 2 },
        },
      };
      const c = curves[dir];
      if (intoTurn <= TURN_ARC_LEN) {
        return evalQuadBezier(c.p0, c.p1, c.p2, intoTurn / TURN_ARC_LEN);
      }
      const after = intoTurn - TURN_ARC_LEN;
      return {
        x: c.p2.x + c.exitDir.dx * after,
        y: c.p2.y + c.exitDir.dy * after,
        angle: c.exitDir.angle,
      };
    }

    if (dir === 'N') {
      return { x: CENTER + offset, y: s, angle: Math.PI / 2 };
    }
    if (dir === 'S') {
      return { x: CENTER - offset, y: SIZE - s, angle: -Math.PI / 2 };
    }
    if (dir === 'W') {
      return { x: s, y: CENTER - offset, angle: 0 };
    }
    return { x: SIZE - s, y: CENTER + offset, angle: Math.PI };
  }

  class IntersectionWorld {
    constructor(mode) {
      this.mode = mode;
      this.fixedGreenSec = 30.0;
      this.reset();
    }

    reset() {
      this.simTime = 0;
      this.phase = 'NS_GREEN';
      this.phaseElapsed = 0;
      this.phaseDuration = this.mode === 'fixed' ? this.fixedGreenSec : 18.0;
      this.emergencyActive = false;
      this.emergencyAxis = null;
      this.failSafeActive = false;
      this.lastComputedPcu = 0;

      this.phaseHistory = [];
      this.lastHistoryMark = -1;

      this.vehicles = [];
      this.backlogs = {
        N: [[], []],
        S: [[], []],
        E: [[], []],
        W: [[], []],
      };

      this.totalSpawned = 0;
      this.totalCleared = 0;
      this.completedWaitSum = 0;
      this.maxQueueLength = 0;
      this.currentQueueLength = 0;
      this.idleFuelLiters = 0;
      this.lastAmbulanceClearSec = null;
      this.nextVehId = 1;
    }

    spawnVehicle(event) {
      const spec = VEHICLE_SPECS[event.type];
      const lateral = event.type === 'motorcycle' ? (event.bikeSide ? 3.5 : -3.5) : 0;
      const veh = {
        id: this.nextVehId++,
        type: event.type,
        dir: event.dir,
        lane: event.lane,
        turn: event.turn,
        lateral,
        color: spec.colors[event.colorIdx % spec.colors.length],
        length: spec.length,
        width: spec.width,
        pcu: spec.pcu,
        maxSpeed: spec.maxSpeed,
        maxAccel: spec.maxAccel,
        comfortDecel: spec.comfortDecel,
        minGap: spec.minGap,
        timeHeadway: spec.timeHeadway,
        reactionSec: spec.reactionSec,
        reactionTimer: 0,
        wasStopped: false,
        isBraking: false,
        idleFuelLph: spec.idleFuelLph,
        s: -spec.length,
        speed: spec.maxSpeed * 0.72,
        spawnTime: this.simTime,
        waitTime: 0,
        clearedCounted: false,
      };
      this.totalSpawned += 1;

      const laneVehs = this.vehicles.filter((v) => v.dir === veh.dir && v.lane === veh.lane);
      let minRear = Infinity;
      for (let i = 0; i < laneVehs.length; i++) {
        const rear = laneVehs[i].s - laneVehs[i].length * 0.5;
        if (rear < minRear) minRear = rear;
      }

      if (minRear > 10 && this.backlogs[veh.dir][veh.lane].length === 0) {
        this.vehicles.push(veh);
      } else {
        veh.speed = 0;
        veh.wasStopped = true;
        this.backlogs[veh.dir][veh.lane].push(veh);
      }
    }

    getLightState(dir) {
      const ns = isAxisNS(dir);
      if (ns) {
        if (this.phase === 'NS_GREEN') return 'green';
        if (this.phase === 'NS_YELLOW') return 'yellow';
        return 'red';
      }
      if (this.phase === 'EW_GREEN') return 'green';
      if (this.phase === 'EW_YELLOW') return 'yellow';
      return 'red';
    }

    computeAxisDemand(axis) {
      let pcu = 0;
      let count = 0;
      for (let i = 0; i < this.vehicles.length; i++) {
        const v = this.vehicles[i];
        const vAxis = isAxisNS(v.dir) ? 'NS' : 'EW';
        if (vAxis === axis && v.s <= STOP_S + 4) {
          pcu += v.pcu;
          count += 1;
        }
      }
      const dirs = axis === 'NS' ? ['N', 'S'] : ['E', 'W'];
      for (let d = 0; d < dirs.length; d++) {
        for (let l = 0; l < 2; l++) {
          const bl = this.backlogs[dirs[d]][l];
          for (let k = 0; k < bl.length; k++) {
            pcu += bl[k].pcu;
            count += 1;
          }
        }
      }
      return { pcu, count };
    }

    getApproachQueueStats(dir) {
      let count = 0;
      let waitSum = 0;
      for (let l = 0; l < 2; l++) {
        const bl = this.backlogs[dir][l];
        for (let k = 0; k < bl.length; k++) {
          count += 1;
          waitSum += bl[k].waitTime;
        }
      }
      for (let i = 0; i < this.vehicles.length; i++) {
        const v = this.vehicles[i];
        if (v.dir === dir && v.s <= STOP_S + 6 && v.speed < 12) {
          count += 1;
          waitSum += v.waitTime;
        }
      }
      return { count, avgWait: count > 0 ? waitSum / count : 0 };
    }

    findApproachingAmbulanceAxis() {
      for (let i = 0; i < this.vehicles.length; i++) {
        const v = this.vehicles[i];
        if (v.type === 'ambulance' && v.s < CLEAR_S) {
          return isAxisNS(v.dir) ? 'NS' : 'EW';
        }
      }
      for (let d = 0; d < DIRECTIONS.length; d++) {
        const dir = DIRECTIONS[d];
        for (let l = 0; l < 2; l++) {
          const bl = this.backlogs[dir][l];
          for (let k = 0; k < bl.length; k++) {
            if (bl[k].type === 'ambulance') {
              return isAxisNS(dir) ? 'NS' : 'EW';
            }
          }
        }
      }
      return null;
    }

    recordPhaseHistory() {
      if (this.simTime - this.lastHistoryMark < 0.5) return;
      this.lastHistoryMark = this.simTime;
      this.phaseHistory.push(this.phase);
      if (this.phaseHistory.length > 120) {
        this.phaseHistory.shift();
      }
    }

    updateController(dt, failSafeMode) {
      this.failSafeActive = this.mode === 'adaptive' && failSafeMode;
      this.phaseElapsed += dt;

      if (this.mode === 'fixed' || this.failSafeActive) {
        this.emergencyActive = false;
        this.emergencyAxis = null;
        if (this.phase === 'NS_GREEN' && this.phaseElapsed >= this.fixedGreenSec) {
          this.phase = 'NS_YELLOW';
          this.phaseElapsed = 0;
          this.phaseDuration = YELLOW_TIME;
        } else if (this.phase === 'NS_YELLOW' && this.phaseElapsed >= YELLOW_TIME) {
          this.phase = 'NS_ALL_RED';
          this.phaseElapsed = 0;
          this.phaseDuration = ALL_RED_TIME;
        } else if (this.phase === 'NS_ALL_RED' && this.phaseElapsed >= ALL_RED_TIME) {
          this.phase = 'EW_GREEN';
          this.phaseElapsed = 0;
          this.phaseDuration = this.fixedGreenSec;
        } else if (this.phase === 'EW_GREEN' && this.phaseElapsed >= this.fixedGreenSec) {
          this.phase = 'EW_YELLOW';
          this.phaseElapsed = 0;
          this.phaseDuration = YELLOW_TIME;
        } else if (this.phase === 'EW_YELLOW' && this.phaseElapsed >= YELLOW_TIME) {
          this.phase = 'EW_ALL_RED';
          this.phaseElapsed = 0;
          this.phaseDuration = ALL_RED_TIME;
        } else if (this.phase === 'EW_ALL_RED' && this.phaseElapsed >= ALL_RED_TIME) {
          this.phase = 'NS_GREEN';
          this.phaseElapsed = 0;
          this.phaseDuration = this.fixedGreenSec;
        }
        this.recordPhaseHistory();
        return;
      }

      const ambAxis = this.findApproachingAmbulanceAxis();
      this.emergencyAxis = ambAxis;
      this.emergencyActive = ambAxis !== null;

      if (ambAxis) {
        if (ambAxis === 'NS') {
          if (this.phase === 'EW_GREEN') {
            this.phase = 'EW_YELLOW';
            this.phaseElapsed = 0;
            this.phaseDuration = EMERGENCY_YELLOW_TIME;
            this.recordPhaseHistory();
            return;
          }
          if (this.phase === 'EW_YELLOW' && this.phaseElapsed >= EMERGENCY_YELLOW_TIME) {
            this.phase = 'EW_ALL_RED';
            this.phaseElapsed = 0;
            this.phaseDuration = ALL_RED_TIME;
            this.recordPhaseHistory();
            return;
          }
          if (this.phase === 'EW_ALL_RED' && this.phaseElapsed >= ALL_RED_TIME) {
            this.phase = 'NS_GREEN';
            this.phaseElapsed = 0;
            this.phaseDuration = T_MAX;
            this.recordPhaseHistory();
            return;
          }
          if (this.phase === 'NS_GREEN') {
            this.phaseDuration = Math.max(this.phaseDuration, this.phaseElapsed + 5.0);
            this.recordPhaseHistory();
            return;
          }
        } else {
          if (this.phase === 'NS_GREEN') {
            this.phase = 'NS_YELLOW';
            this.phaseElapsed = 0;
            this.phaseDuration = EMERGENCY_YELLOW_TIME;
            this.recordPhaseHistory();
            return;
          }
          if (this.phase === 'NS_YELLOW' && this.phaseElapsed >= EMERGENCY_YELLOW_TIME) {
            this.phase = 'NS_ALL_RED';
            this.phaseElapsed = 0;
            this.phaseDuration = ALL_RED_TIME;
            this.recordPhaseHistory();
            return;
          }
          if (this.phase === 'NS_ALL_RED' && this.phaseElapsed >= ALL_RED_TIME) {
            this.phase = 'EW_GREEN';
            this.phaseElapsed = 0;
            this.phaseDuration = T_MAX;
            this.recordPhaseHistory();
            return;
          }
          if (this.phase === 'EW_GREEN') {
            this.phaseDuration = Math.max(this.phaseDuration, this.phaseElapsed + 5.0);
            this.recordPhaseHistory();
            return;
          }
        }
      }

      if (this.phase === 'NS_GREEN' || this.phase === 'EW_GREEN') {
        const activeAxis = this.phase === 'NS_GREEN' ? 'NS' : 'EW';
        const oppAxis = activeAxis === 'NS' ? 'EW' : 'NS';
        const activeDemand = this.computeAxisDemand(activeAxis);
        const oppDemand = this.computeAxisDemand(oppAxis);

        this.lastComputedPcu = activeDemand.pcu;
        const dynamicTarget = clip(T_MIN + K_PCU * activeDemand.pcu, T_MIN, T_MAX);
        this.phaseDuration = clip(
          Math.max(this.phaseDuration, dynamicTarget),
          T_MIN,
          T_MAX
        );

        const gapOut =
          this.phaseElapsed >= T_MIN &&
          activeDemand.pcu < 1.0 &&
          oppDemand.pcu >= 1.5;

        const maxOut = this.phaseElapsed >= this.phaseDuration;

        if (gapOut || maxOut) {
          this.phase = activeAxis === 'NS' ? 'NS_YELLOW' : 'EW_YELLOW';
          this.phaseElapsed = 0;
          this.phaseDuration = YELLOW_TIME;
        }
      } else if (this.phase === 'NS_YELLOW' && this.phaseElapsed >= YELLOW_TIME) {
        this.phase = 'NS_ALL_RED';
        this.phaseElapsed = 0;
        this.phaseDuration = ALL_RED_TIME;
      } else if (this.phase === 'NS_ALL_RED' && this.phaseElapsed >= ALL_RED_TIME) {
        const ewDemand = this.computeAxisDemand('EW');
        this.lastComputedPcu = ewDemand.pcu;
        this.phase = 'EW_GREEN';
        this.phaseElapsed = 0;
        this.phaseDuration = clip(T_MIN + K_PCU * ewDemand.pcu, T_MIN, T_MAX);
      } else if (this.phase === 'EW_YELLOW' && this.phaseElapsed >= YELLOW_TIME) {
        this.phase = 'EW_ALL_RED';
        this.phaseElapsed = 0;
        this.phaseDuration = ALL_RED_TIME;
      } else if (this.phase === 'EW_ALL_RED' && this.phaseElapsed >= ALL_RED_TIME) {
        const nsDemand = this.computeAxisDemand('NS');
        this.lastComputedPcu = nsDemand.pcu;
        this.phase = 'NS_GREEN';
        this.phaseElapsed = 0;
        this.phaseDuration = clip(T_MIN + K_PCU * nsDemand.pcu, T_MIN, T_MAX);
      }
      this.recordPhaseHistory();
    }

    step(dt, failSafeMode) {
      this.simTime += dt;
      this.updateController(dt, failSafeMode);

      let backlogQueued = 0;
      for (let d = 0; d < DIRECTIONS.length; d++) {
        const dir = DIRECTIONS[d];
        for (let lane = 0; lane < 2; lane++) {
          const queue = this.backlogs[dir][lane];
          if (queue.length === 0) continue;

          for (let k = 0; k < queue.length; k++) {
            const bv = queue[k];
            bv.waitTime += dt;
            this.idleFuelLiters += (bv.idleFuelLph / 3600.0) * dt;
          }

          let minRear = Infinity;
          for (let i = 0; i < this.vehicles.length; i++) {
            const v = this.vehicles[i];
            if (v.dir === dir && v.lane === lane) {
              const rear = v.s - v.length * 0.5;
              if (rear < minRear) minRear = rear;
            }
          }
          if (minRear > 10) {
            const nextV = queue.shift();
            nextV.s = -nextV.length * 0.5;
            nextV.speed = 14;
            nextV.wasStopped = false;
            this.vehicles.push(nextV);
          }
          backlogQueued += queue.length;
        }
      }

      let onCanvasQueued = 0;

      for (let d = 0; d < DIRECTIONS.length; d++) {
        const dir = DIRECTIONS[d];
        const light = this.getLightState(dir);

        for (let lane = 0; lane < 2; lane++) {
          const laneVehs = [];
          for (let i = 0; i < this.vehicles.length; i++) {
            if (this.vehicles[i].dir === dir && this.vehicles[i].lane === lane) {
              laneVehs.push(this.vehicles[i]);
            }
          }
          laneVehs.sort((a, b) => b.s - a.s);

          for (let i = 0; i < laneVehs.length; i++) {
            const v = laneVehs[i];
            const leader = i > 0 ? laneVehs[i - 1] : null;
            const front = v.s + v.length * 0.5;

            let desiredSpeed = v.maxSpeed;
            if (v.turn === 'left' && v.s >= TURN_ENTRY_S - 32 && v.s <= TURN_ENTRY_S + TURN_ARC_LEN + 12) {
              desiredSpeed = v.maxSpeed * 0.60;
            }

            let obstacleGap = 1e6;
            let relSpeed = 0;
            let hardStopFront = EXIT_S + 100;

            if (leader) {
              const leaderRear = leader.s - leader.length * 0.5;
              const gap = leaderRear - front;
              const effectiveMinGap = (v.type === 'motorcycle' && leader.type === 'motorcycle') ? 4.8 : v.minGap;
              if (gap < obstacleGap) {
                obstacleGap = gap;
                relSpeed = v.speed - leader.speed;
              }
              hardStopFront = Math.min(hardStopFront, leaderRear - effectiveMinGap);
            }

            const mustStopForSignal =
              light === 'red' ||
              (light === 'yellow' && front <= STOP_S - 14);

            if (mustStopForSignal && front <= STOP_S + 3) {
              const stopGap = STOP_S - front;
              if (stopGap < obstacleGap) {
                obstacleGap = stopGap;
                relSpeed = v.speed;
              }
              hardStopFront = Math.min(hardStopFront, STOP_S);
            }

            const s0 = v.minGap;
            const safeGap = Math.max(0.5, obstacleGap);
            const desiredDynGap =
              s0 +
              Math.max(
                0,
                v.speed * v.timeHeadway +
                  (v.speed * relSpeed) / (2 * Math.sqrt(v.maxAccel * v.comfortDecel))
              );

            const freeTerm = 1 - Math.pow(v.speed / Math.max(1, desiredSpeed), 4);
            const intTerm = Math.pow(desiredDynGap / safeGap, 2);
            let accel = v.maxAccel * (freeTerm - intTerm);
            accel = clip(accel, -v.comfortDecel * 2.4, v.maxAccel);

            if (v.wasStopped && accel > 2) {
              v.reactionTimer += dt;
              if (v.reactionTimer < v.reactionSec) {
                accel = 0;
              } else {
                v.wasStopped = false;
                v.reactionTimer = 0;
              }
            }

            v.speed = Math.max(0, v.speed + accel * dt);
            v.isBraking = accel < -14 || v.speed < 6;
            v.s += v.speed * dt;

            if (v.s + v.length * 0.5 > hardStopFront) {
              v.s = hardStopFront - v.length * 0.5;
              v.speed = 0;
              v.isBraking = true;
            }

            if (v.speed < 2.0) {
              v.wasStopped = true;
            } else {
              v.reactionTimer = 0;
            }

            const isQueued = v.s <= STOP_S + 6 && v.speed < 10;
            if (isQueued) {
              v.waitTime += dt;
              onCanvasQueued += 1;
              this.idleFuelLiters += (v.idleFuelLph / 3600.0) * dt;
            }

            const clearMark = v.turn === 'left' ? (TURN_ENTRY_S + TURN_ARC_LEN + 14) : CLEAR_S;
            if (!v.clearedCounted && v.s >= clearMark) {
              v.clearedCounted = true;
              this.totalCleared += 1;
              this.completedWaitSum += v.waitTime;
              if (v.type === 'ambulance') {
                this.lastAmbulanceClearSec = this.simTime - v.spawnTime;
              }
            }
          }
        }
      }

      this.vehicles = this.vehicles.filter((v) => v.s < EXIT_S);

      this.currentQueueLength = onCanvasQueued + backlogQueued;
      if (this.currentQueueLength > this.maxQueueLength) {
        this.maxQueueLength = this.currentQueueLength;
      }
    }

    getAverageWaitSeconds() {
      let activeWait = 0;
      let activeCount = 0;
      for (let i = 0; i < this.vehicles.length; i++) {
        if (!this.vehicles[i].clearedCounted && this.vehicles[i].waitTime > 0) {
          activeWait += this.vehicles[i].waitTime;
          activeCount += 1;
        }
      }
      for (let d = 0; d < DIRECTIONS.length; d++) {
        for (let l = 0; l < 2; l++) {
          const bl = this.backlogs[DIRECTIONS[d]][l];
          for (let k = 0; k < bl.length; k++) {
            activeWait += bl[k].waitTime;
            activeCount += 1;
          }
        }
      }
      const denom = this.totalCleared + activeCount;
      if (denom === 0) return 0;
      return (this.completedWaitSum + activeWait) / denom;
    }

    getRemainingPhaseSec() {
      return Math.max(0, this.phaseDuration - this.phaseElapsed);
    }

    getPhaseProgress() {
      if (this.phaseDuration <= 0.01) return 1;
      return clip(this.phaseElapsed / this.phaseDuration, 0, 1);
    }
  }

  function setupHiDpiCanvas(canvas) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = canvas.getBoundingClientRect();
    const cssSize = Math.max(300, Math.round(Math.min(rect.width || 500, 540)));
    const targetPx = Math.round(cssSize * dpr);
    if (canvas.width !== targetPx || canvas.height !== targetPx) {
      canvas.width = targetPx;
      canvas.height = targetPx;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(targetPx / SIZE, 0, 0, targetPx / SIZE, 0, 0);
    return ctx;
  }

  function drawRoadArrow(ctx, x, y, angle, withLeft) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.fillStyle = 'rgba(203, 213, 225, 0.15)';
    ctx.beginPath();
    ctx.moveTo(10, 0);
    ctx.lineTo(1, -4.5);
    ctx.lineTo(1, -1.6);
    ctx.lineTo(-10, -1.6);
    ctx.lineTo(-10, 1.6);
    ctx.lineTo(1, 1.6);
    ctx.lineTo(1, 4.5);
    ctx.closePath();
    ctx.fill();
    if (withLeft) {
      ctx.strokeStyle = 'rgba(203, 213, 225, 0.15)';
      ctx.lineWidth = 2.1;
      ctx.beginPath();
      ctx.moveTo(-2, 0);
      ctx.quadraticCurveTo(2, -1, 3, -7);
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawTrafficLightPost(ctx, x, y, state, horizontal) {
    const w = horizontal ? 34 : 13;
    const h = horizontal ? 13 : 34;
    ctx.fillStyle = '#090b0e';
    ctx.strokeStyle = '#3d4451';
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.roundRect(x - w / 2, y - h / 2, w, h, 3.5);
    ctx.fill();
    ctx.stroke();

    const bulbs = [
      { key: 'red', color: '#ef4444', dim: '#3b1417', offset: -10 },
      { key: 'yellow', color: '#f59e0b', dim: '#3a290b', offset: 0 },
      { key: 'green', color: '#10b981', dim: '#0d3324', offset: 10 },
    ];

    bulbs.forEach((b) => {
      const bx = horizontal ? x + b.offset : x;
      const by = horizontal ? y : y + b.offset;
      const active = state === b.key;
      ctx.save();
      if (active) {
        ctx.shadowColor = b.color;
        ctx.shadowBlur = 9;
      }
      ctx.fillStyle = active ? b.color : b.dim;
      ctx.beginPath();
      ctx.arc(bx, by, 3.4, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    });
  }

  function drawEnvironment(ctx) {
    ctx.fillStyle = '#0e1014';
    ctx.fillRect(0, 0, SIZE, SIZE);

    const blockSize = CENTER - HALF_R - 20;
    const blocks = [
      [10, 10, blockSize, blockSize],
      [CENTER + HALF_R + 10, 10, blockSize, blockSize],
      [10, CENTER + HALF_R + 10, blockSize, blockSize],
      [CENTER + HALF_R + 10, CENTER + HALF_R + 10, blockSize, blockSize],
    ];
    blocks.forEach(([bx, by, bw, bh]) => {
      ctx.fillStyle = '#15181e';
      ctx.strokeStyle = '#242932';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(bx, by, bw, bh, 8);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = '#1a1e26';
      ctx.beginPath();
      ctx.roundRect(bx + 14, by + 56, bw - 28, bh - 70, 4);
      ctx.fill();
    });

    ctx.fillStyle = '#20242c';
    ctx.fillRect(CENTER - HALF_R, 0, ROAD_W, SIZE);
    ctx.fillRect(0, CENTER - HALF_R, SIZE, ROAD_W);

    ctx.fillStyle = '#242933';
    ctx.fillRect(CENTER - HALF_R, CENTER - HALF_R, ROAD_W, ROAD_W);

    ctx.strokeStyle = '#343b47';
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(CENTER - HALF_R, 0); ctx.lineTo(CENTER - HALF_R, CENTER - HALF_R);
    ctx.moveTo(CENTER + HALF_R, 0); ctx.lineTo(CENTER + HALF_R, CENTER - HALF_R);
    ctx.moveTo(CENTER - HALF_R, CENTER + HALF_R); ctx.lineTo(CENTER - HALF_R, SIZE);
    ctx.moveTo(CENTER + HALF_R, CENTER + HALF_R); ctx.lineTo(CENTER + HALF_R, SIZE);
    ctx.moveTo(0, CENTER - HALF_R); ctx.lineTo(CENTER - HALF_R, CENTER - HALF_R);
    ctx.moveTo(0, CENTER + HALF_R); ctx.lineTo(CENTER - HALF_R, CENTER + HALF_R);
    ctx.moveTo(CENTER + HALF_R, CENTER - HALF_R); ctx.lineTo(SIZE, CENTER - HALF_R);
    ctx.moveTo(CENTER + HALF_R, CENTER + HALF_R); ctx.lineTo(SIZE, CENTER + HALF_R);
    ctx.stroke();

    ctx.strokeStyle = 'rgba(217, 119, 6, 0.52)';
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    ctx.moveTo(CENTER - 1.5, 0); ctx.lineTo(CENTER - 1.5, STOP_S - 6);
    ctx.moveTo(CENTER + 1.5, 0); ctx.lineTo(CENTER + 1.5, STOP_S - 6);
    ctx.moveTo(CENTER - 1.5, CLEAR_S + 6); ctx.lineTo(CENTER - 1.5, SIZE);
    ctx.moveTo(CENTER + 1.5, CLEAR_S + 6); ctx.lineTo(CENTER + 1.5, SIZE);
    ctx.moveTo(0, CENTER - 1.5); ctx.lineTo(STOP_S - 6, CENTER - 1.5);
    ctx.moveTo(0, CENTER + 1.5); ctx.lineTo(STOP_S - 6, CENTER + 1.5);
    ctx.moveTo(CLEAR_S + 6, CENTER - 1.5); ctx.lineTo(SIZE, CENTER - 1.5);
    ctx.moveTo(CLEAR_S + 6, CENTER + 1.5); ctx.lineTo(SIZE, CENTER + 1.5);
    ctx.stroke();

    ctx.strokeStyle = 'rgba(156, 163, 175, 0.22)';
    ctx.lineWidth = 1;
    ctx.setLineDash([8, 8]);
    ctx.beginPath();
    [CENTER - 29, CENTER + 29].forEach((pos) => {
      ctx.moveTo(pos, 0); ctx.lineTo(pos, STOP_S - 6);
      ctx.moveTo(pos, CLEAR_S + 6); ctx.lineTo(pos, SIZE);
      ctx.moveTo(0, pos); ctx.lineTo(STOP_S - 6, pos);
      ctx.moveTo(CLEAR_S + 6, pos); ctx.lineTo(SIZE, pos);
    });
    ctx.stroke();
    ctx.setLineDash([]);

    drawRoadArrow(ctx, CENTER + 41, 145, Math.PI / 2, true);
    drawRoadArrow(ctx, CENTER + 17, 145, Math.PI / 2, false);
    drawRoadArrow(ctx, CENTER - 41, SIZE - 145, -Math.PI / 2, true);
    drawRoadArrow(ctx, CENTER - 17, SIZE - 145, -Math.PI / 2, false);
    drawRoadArrow(ctx, 145, CENTER - 41, 0, true);
    drawRoadArrow(ctx, 145, CENTER - 17, 0, false);
    drawRoadArrow(ctx, SIZE - 145, CENTER + 41, Math.PI, true);
    drawRoadArrow(ctx, SIZE - 145, CENTER + 17, Math.PI, false);

    ctx.fillStyle = 'rgba(229, 231, 235, 0.14)';
    for (let offset = -50; offset <= 44; offset += 12) {
      ctx.fillRect(CENTER + offset, CENTER - HALF_R - 14, 6, 12);
      ctx.fillRect(CENTER + offset, CENTER + HALF_R + 2, 6, 12);
      ctx.fillRect(CENTER - HALF_R - 14, CENTER + offset, 12, 6);
      ctx.fillRect(CENTER + HALF_R + 2, CENTER + offset, 12, 6);
    }

    ctx.strokeStyle = 'rgba(229, 231, 235, 0.62)';
    ctx.lineWidth = 2.3;
    ctx.beginPath();
    ctx.moveTo(CENTER + 3, STOP_S); ctx.lineTo(CENTER + HALF_R - 2, STOP_S);
    ctx.moveTo(CENTER - HALF_R + 2, CLEAR_S); ctx.lineTo(CENTER - 3, CLEAR_S);
    ctx.moveTo(STOP_S, CENTER - HALF_R + 2); ctx.lineTo(STOP_S, CENTER - 3);
    ctx.moveTo(CLEAR_S, CENTER + 3); ctx.lineTo(CLEAR_S, CENTER + HALF_R - 2);
    ctx.stroke();

    ctx.font = '600 10px "Plus Jakarta Sans", sans-serif';
    ctx.fillStyle = '#6b7280';
    ctx.textAlign = 'center';
    ctx.fillText('N', CENTER + 29, 13);
    ctx.fillText('S', CENTER - 29, SIZE - 6);
    ctx.fillText('W', 10, CENTER - 25);
    ctx.fillText('E', SIZE - 10, CENTER + 33);
    ctx.textAlign = 'left';
  }

  function drawIntersection(ctx, world, flashClock) {
    drawEnvironment(ctx);

    const nsLight = world.getLightState('N');
    const ewLight = world.getLightState('E');

    drawTrafficLightPost(ctx, CENTER + HALF_R + 18, CENTER - HALF_R - 22, nsLight, false);
    drawTrafficLightPost(ctx, CENTER - HALF_R - 18, CENTER + HALF_R + 22, nsLight, false);
    drawTrafficLightPost(ctx, CENTER - HALF_R - 22, CENTER - HALF_R - 18, ewLight, true);
    drawTrafficLightPost(ctx, CENTER + HALF_R + 22, CENTER + HALF_R + 18, ewLight, true);

    const remSec = Math.ceil(world.getRemainingPhaseSec());
    const progress = world.getPhaseProgress();
    const activeColor =
      world.phase.includes('ALL_RED') ? '#ef4444'
        : world.phase.includes('YELLOW') ? '#f59e0b'
          : (world.emergencyActive ? '#ef4444' : '#10b981');

    ctx.fillStyle = 'rgba(14, 16, 20, 0.92)';
    ctx.beginPath();
    ctx.arc(CENTER, CENTER, 24, 0, Math.PI * 2);
    ctx.fill();

    ctx.strokeStyle = '#262b35';
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    ctx.arc(CENTER, CENTER, 22, 0, Math.PI * 2);
    ctx.stroke();

    const startAng = -Math.PI / 2;
    const endAng = startAng + (1 - progress) * Math.PI * 2;
    ctx.strokeStyle = activeColor;
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    ctx.arc(CENTER, CENTER, 22, startAng, endAng);
    ctx.stroke();

    ctx.fillStyle = '#f8fafc';
    ctx.font = '600 13px "JetBrains Mono", monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(`${remSec}s`, CENTER, CENTER - 4);
    ctx.font = '600 8px "Plus Jakarta Sans", sans-serif';
    ctx.fillStyle = activeColor;
    const centerLabel = world.phase.includes('ALL_RED')
      ? 'CLEAR'
      : (world.phase.startsWith('NS') ? 'N-S' : 'E-W');
    ctx.fillText(centerLabel, CENTER, CENTER + 10);
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';

    for (let i = 0; i < world.vehicles.length; i++) {
      drawVehicle(ctx, world.vehicles[i], flashClock);
    }

    if (world.mode === 'adaptive' && world.emergencyActive && !world.failSafeActive) {
      ctx.fillStyle = '#dc2626';
      ctx.beginPath();
      ctx.roundRect(CENTER - 126, 10, 252, 24, 5);
      ctx.fill();
      ctx.fillStyle = '#ffffff';
      ctx.font = '600 10px "Plus Jakarta Sans", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(`EMERGENCY GREEN CORRIDOR (${world.emergencyAxis})`, CENTER, 25);
      ctx.textAlign = 'left';
    }

    if (world.failSafeActive) {
      ctx.fillStyle = 'rgba(156, 163, 175, 0.16)';
      ctx.fillRect(0, 0, SIZE, SIZE);

      ctx.fillStyle = 'rgba(20, 22, 26, 0.95)';
      ctx.strokeStyle = '#f59e0b';
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(CENTER - 155, 12, 310, 36, 6);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = '#fef3c7';
      ctx.font = '600 10px "Plus Jakarta Sans", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('FOG / CAMERA FEED LOST — FAIL-SAFE', CENTER, 27);
      ctx.font = '500 10px "JetBrains Mono", monospace';
      ctx.fillStyle = '#f59e0b';
      ctx.fillText(`Fixed ${world.fixedGreenSec}s timing active`, CENTER, 41);
      ctx.textAlign = 'left';
    }
  }

  function drawVehicle(ctx, v, flashClock) {
    const pos = laneToWorld(v.dir, v.lane, v.s, v.turn, v.lateral);
    ctx.save();
    ctx.translate(pos.x, pos.y);
    ctx.rotate(pos.angle);

    const halfL = v.length * 0.5;
    const halfW = v.width * 0.5;

    ctx.fillStyle = 'rgba(0, 0, 0, 0.36)';
    ctx.beginPath();
    ctx.roundRect(-halfL + 1.5, -halfW + 1.5, v.length, v.width, 3);
    ctx.fill();

    if (v.speed > 14) {
      ctx.fillStyle = 'rgba(254, 249, 195, 0.08)';
      ctx.beginPath();
      ctx.moveTo(halfL, -halfW * 0.6);
      ctx.lineTo(halfL + 16, -halfW * 1.4);
      ctx.lineTo(halfL + 16, halfW * 1.4);
      ctx.lineTo(halfL, halfW * 0.6);
      ctx.closePath();
      ctx.fill();
    }

    if (v.type === 'ambulance') {
      const redPhase = Math.sin(flashClock * 16) > 0;
      ctx.save();
      ctx.shadowColor = redPhase ? '#ef4444' : '#3b82f6';
      ctx.shadowBlur = 14;
      ctx.fillStyle = '#ffffff';
      ctx.beginPath();
      ctx.roundRect(-halfL, -halfW, v.length, v.width, 3);
      ctx.fill();
      ctx.restore();

      ctx.fillStyle = '#ef4444';
      ctx.fillRect(-5, -1.5, 8, 3);
      ctx.fillRect(-2.5, -4, 3, 8);

      ctx.fillStyle = redPhase ? '#ef4444' : '#3b82f6';
      ctx.fillRect(halfL - 7, -halfW + 1, 3, halfW - 1);
      ctx.fillStyle = redPhase ? '#3b82f6' : '#ef4444';
      ctx.fillRect(halfL - 7, 0, 3, halfW - 1);
    } else if (v.type === 'motorcycle') {
      ctx.fillStyle = v.color;
      ctx.beginPath();
      ctx.roundRect(-halfL, -halfW, v.length, v.width, 3);
      ctx.fill();

      ctx.fillStyle = '#111827';
      ctx.beginPath();
      ctx.arc(-1, 0, 2.3, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = 'rgba(254, 240, 138, 0.9)';
      ctx.fillRect(halfL - 1.5, -1.2, 1.8, 2.4);
    } else if (v.type === 'bus') {
      ctx.fillStyle = v.color;
      ctx.beginPath();
      ctx.roundRect(-halfL, -halfW, v.length, v.width, 2.5);
      ctx.fill();

      ctx.fillStyle = 'rgba(17, 24, 39, 0.82)';
      ctx.fillRect(halfL - 6, -halfW + 1.5, 4, v.width - 3);
      ctx.fillStyle = 'rgba(255, 255, 255, 0.22)';
      ctx.fillRect(-halfL + 6, -halfW + 3, 8, v.width - 6);
      ctx.fillRect(-halfL + 18, -halfW + 3, 8, v.width - 6);
    } else if (v.type === 'truck') {
      ctx.fillStyle = '#cbd5e1';
      ctx.beginPath();
      ctx.roundRect(-halfL, -halfW, v.length - 9, v.width, 2);
      ctx.fill();
      ctx.fillStyle = v.color;
      ctx.beginPath();
      ctx.roundRect(halfL - 10, -halfW + 0.5, 10, v.width - 1, 2);
      ctx.fill();
      ctx.fillStyle = 'rgba(17, 24, 39, 0.78)';
      ctx.fillRect(halfL - 4, -halfW + 2, 3, v.width - 4);
    } else {
      ctx.fillStyle = v.color;
      ctx.beginPath();
      ctx.roundRect(-halfL, -halfW, v.length, v.width, 3);
      ctx.fill();

      ctx.fillStyle = 'rgba(17, 24, 39, 0.72)';
      ctx.fillRect(-3, -halfW + 1.8, 8.5, v.width - 3.6);
    }

    if (v.turn === 'left' && v.s > STOP_S - 65 && v.s < TURN_ENTRY_S + TURN_ARC_LEN + 8) {
      if (Math.sin(flashClock * 12) > 0) {
        ctx.fillStyle = '#fbbf24';
        ctx.fillRect(halfL - 2.5, -halfW - 0.5, 2.5, 2);
      }
    }

    if (v.isBraking) {
      ctx.fillStyle = '#ef4444';
      ctx.fillRect(-halfL - 0.5, -halfW + 1, 1.8, 2.4);
      ctx.fillRect(-halfL - 0.5, halfW - 3.4, 1.8, 2.4);
    }

    ctx.restore();
  }

  const fixedCanvas = document.getElementById('canvas-fixed');
  const adaptiveCanvas = document.getElementById('canvas-adaptive');
  if (!fixedCanvas || !adaptiveCanvas) return;

  const fixedWorld = new IntersectionWorld('fixed');
  const adaptiveWorld = new IntersectionWorld('adaptive');

  let seed = 2083;
  let rng = createMulberry32(seed);
  let speedMultiplier = 1;
  let paused = false;
  let failSafeMode = false;
  let ratesPerMin = { ...SCENARIOS.morning_rush };
  let arrivalAccum = { N: 0, S: 0, E: 0, W: 0 };

  let waitChart = null;
  let co2Chart = null;
  let lastChartSampleSec = -10;
  const chartLabels = [];
  const chartFixedWait = [];
  const chartAdaptiveWait = [];
  const chartFixedCo2 = [];
  const chartAdaptiveCo2 = [];

  function initLiveCharts() {
    if (!window.Chart) return;
    const waitEl = document.getElementById('chart-sim-wait');
    if (waitEl) {
      if (waitChart) waitChart.destroy();
      waitChart = new Chart(waitEl.getContext('2d'), {
        type: 'line',
        data: {
          labels: chartLabels,
          datasets: [
            {
              label: 'Fixed Avg Wait (s)',
              data: chartFixedWait,
              borderColor: '#ef4444',
              backgroundColor: 'rgba(239, 68, 68, 0.08)',
              borderWidth: 1.8,
              fill: true,
              tension: 0.25,
              pointRadius: 0,
            },
            {
              label: 'Smart Avg Wait (s)',
              data: chartAdaptiveWait,
              borderColor: '#10b981',
              backgroundColor: 'rgba(16, 185, 129, 0.08)',
              borderWidth: 1.8,
              fill: true,
              tension: 0.25,
              pointRadius: 0,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: {
              position: 'top',
              align: 'end',
              labels: { boxWidth: 8, usePointStyle: true, color: '#9ca3af', font: { size: 10 } },
            },
          },
          scales: {
            x: {
              grid: { color: '#1e2128' },
              ticks: { maxTicksLimit: 8, color: '#8b94a3', font: { size: 10, family: "'JetBrains Mono', monospace" } },
            },
            y: {
              beginAtZero: true,
              grid: { color: '#1e2128' },
              ticks: { color: '#8b94a3', font: { size: 10, family: "'JetBrains Mono', monospace" } },
            },
          },
        },
      });
    }

    const co2El = document.getElementById('chart-sim-co2');
    if (co2El) {
      if (co2Chart) co2Chart.destroy();
      co2Chart = new Chart(co2El.getContext('2d'), {
        type: 'line',
        data: {
          labels: chartLabels,
          datasets: [
            {
              label: 'Fixed Idle CO₂ (g)',
              data: chartFixedCo2,
              borderColor: '#ef4444',
              backgroundColor: 'rgba(239, 68, 68, 0.08)',
              borderWidth: 1.8,
              fill: true,
              tension: 0.25,
              pointRadius: 0,
            },
            {
              label: 'Smart Idle CO₂ (g)',
              data: chartAdaptiveCo2,
              borderColor: '#10b981',
              backgroundColor: 'rgba(16, 185, 129, 0.08)',
              borderWidth: 1.8,
              fill: true,
              tension: 0.25,
              pointRadius: 0,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: {
              position: 'top',
              align: 'end',
              labels: { boxWidth: 8, usePointStyle: true, color: '#9ca3af', font: { size: 10 } },
            },
          },
          scales: {
            x: {
              grid: { color: '#1e2128' },
              ticks: { maxTicksLimit: 8, color: '#8b94a3', font: { size: 10, family: "'JetBrains Mono', monospace" } },
            },
            y: {
              beginAtZero: true,
              grid: { color: '#1e2128' },
              ticks: { color: '#8b94a3', font: { size: 10, family: "'JetBrains Mono', monospace" } },
            },
          },
        },
      });
    }
  }

  function pickVehicleType() {
    const r = rng();
    if (r < 0.65) return 'motorcycle';
    if (r < 0.87) return 'car';
    if (r < 0.95) return 'bus';
    return 'truck';
  }

  function generateSeededArrivals(dt) {
    for (let d = 0; d < DIRECTIONS.length; d++) {
      const dir = DIRECTIONS[d];
      const lambdaPerSec = ratesPerMin[dir] / 60.0;
      arrivalAccum[dir] += lambdaPerSec * dt;

      while (arrivalAccum[dir] >= 1.0) {
        arrivalAccum[dir] -= (0.65 + rng() * 0.70);
        const type = pickVehicleType();
        const lane = rng() < 0.52 ? 0 : 1;
        const turn = (lane === 0 && rng() < 0.24) ? 'left' : 'straight';
        const bikeSide = rng() < 0.5;
        const colorIdx = Math.floor(rng() * 16);
        const evt = { dir, type, lane, turn, bikeSide, colorIdx };

        fixedWorld.spawnVehicle(evt);
        adaptiveWorld.spawnVehicle(evt);
      }
    }
  }

  function dispatchEmergencyAmbulance() {
    const fixedNsRed = fixedWorld.getLightState('N') === 'red';
    const candidateDirs = fixedNsRed ? ['N', 'S'] : ['E', 'W'];
    const dir = candidateDirs[Math.floor(rng() * candidateDirs.length)];
    const evt = { dir, type: 'ambulance', lane: 1, turn: 'straight', bikeSide: false, colorIdx: 0 };
    fixedWorld.lastAmbulanceClearSec = null;
    adaptiveWorld.lastAmbulanceClearSec = null;
    fixedWorld.spawnVehicle(evt);
    adaptiveWorld.spawnVehicle(evt);
    const resEl = document.getElementById('sim-emergency-result');
    if (resEl) {
      resEl.textContent = `Ambulance dispatched on ${dir} approach — tracking Fixed vs. Smart clearance...`;
      resEl.classList.remove('hidden');
    }
  }

  function resetSimulation(newSeed) {
    if (typeof newSeed === 'number') seed = newSeed;
    rng = createMulberry32(seed);
    arrivalAccum = { N: 0.4, S: 0.3, E: 0.2, W: 0.2 };
    fixedWorld.reset();
    adaptiveWorld.reset();
    chartLabels.length = 0;
    chartFixedWait.length = 0;
    chartAdaptiveWait.length = 0;
    chartFixedCo2.length = 0;
    chartAdaptiveCo2.length = 0;
    lastChartSampleSec = -10;
    if (waitChart) waitChart.update('none');
    if (co2Chart) co2Chart.update('none');
    const resEl = document.getElementById('sim-emergency-result');
    if (resEl) resEl.classList.add('hidden');
    document.getElementById('sim-seed-label').textContent = String(seed);

    for (let i = 0; i < 8; i++) {
      generateSeededArrivals(1.2);
      fixedWorld.step(0.25, failSafeMode);
      adaptiveWorld.step(0.25, failSafeMode);
    }
  }

  function formatSimClock(sec) {
    const mins = Math.floor(sec / 60);
    const rem = Math.floor(sec % 60);
    return `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
  }

  function formatPhaseLabel(world) {
    if (world.phase.includes('ALL_RED')) {
      return `ALL RED ${Math.ceil(world.getRemainingPhaseSec())}s`;
    }
    const axis = world.phase.startsWith('NS') ? 'NS' : 'EW';
    const state = world.phase.includes('YELLOW') ? 'YELLOW' : 'GREEN';
    const rem = Math.ceil(world.getRemainingPhaseSec());
    return `${axis} ${state} ${rem}s`;
  }

  let lastKpiUpdate = 0;
  function updateDashboardKPIs(nowMs) {
    if (nowMs - lastKpiUpdate < 160) return;
    lastKpiUpdate = nowMs;

    const fixedWait = fixedWorld.getAverageWaitSeconds();
    const adaptWait = adaptiveWorld.getAverageWaitSeconds();
    const waitReductionPct = fixedWait > 0.5 ? ((fixedWait - adaptWait) / fixedWait) * 100 : 0;

    document.getElementById('kpi-wait-fixed').textContent = `${fixedWait.toFixed(1)}s`;
    document.getElementById('kpi-wait-adaptive').textContent = `${adaptWait.toFixed(1)}s`;
    const badge = document.getElementById('kpi-wait-badge');
    if (waitReductionPct >= 0) {
      badge.textContent = `-${waitReductionPct.toFixed(0)}%`;
      badge.className = 'font-mono tabular font-medium text-emerald-400';
    } else {
      badge.textContent = `+${Math.abs(waitReductionPct).toFixed(0)}%`;
      badge.className = 'font-mono tabular font-medium text-amber-400';
    }

    document.getElementById('kpi-queue-fixed').textContent = String(fixedWorld.maxQueueLength);
    document.getElementById('kpi-queue-adaptive').textContent = String(adaptiveWorld.maxQueueLength);
    const qPct = fixedWorld.maxQueueLength > 0
      ? ((fixedWorld.maxQueueLength - adaptiveWorld.maxQueueLength) / fixedWorld.maxQueueLength) * 100
      : 0;
    const qBadge = document.getElementById('kpi-queue-badge');
    qBadge.textContent = qPct >= 0 ? `-${qPct.toFixed(0)}%` : `+${Math.abs(qPct).toFixed(0)}%`;
    qBadge.className = qPct >= 0 ? 'font-mono tabular text-[11px] font-medium text-emerald-400' : 'font-mono tabular text-[11px] text-amber-400';

    document.getElementById('kpi-cleared-fixed').textContent = String(fixedWorld.totalCleared);
    document.getElementById('kpi-cleared-adaptive').textContent = String(adaptiveWorld.totalCleared);
    const clearedPct = fixedWorld.totalCleared > 0
      ? ((adaptiveWorld.totalCleared - fixedWorld.totalCleared) / fixedWorld.totalCleared) * 100
      : 0;
    document.getElementById('kpi-cleared-badge').textContent = `${clearedPct >= 0 ? '+' : ''}${clearedPct.toFixed(0)}%`;

    const fuelFixedL = fixedWorld.idleFuelLiters;
    const fuelAdaptL = adaptiveWorld.idleFuelLiters;
    const fuelSavedL = Math.max(0, fuelFixedL - fuelAdaptL);
    const fuelPct = fuelFixedL > 0.0005 ? ((fuelFixedL - fuelAdaptL) / fuelFixedL) * 100 : 0;
    const fuelSavedNpr = fuelSavedL * FUEL_PRICE_NPR_PER_L;

    const co2FixedKg = fuelFixedL * CO2_KG_PER_L;
    const co2AdaptKg = fuelAdaptL * CO2_KG_PER_L;
    const co2AvoidedKg = Math.max(0, co2FixedKg - co2AdaptKg);
    const co2Pct = co2FixedKg > 0.001 ? ((co2FixedKg - co2AdaptKg) / co2FixedKg) * 100 : 0;

    document.getElementById('kpi-fuel-npr').textContent = `NPR ${fuelSavedNpr.toFixed(1)}`;
    document.getElementById('kpi-fuel-liters').textContent = `${fuelSavedL.toFixed(3)} L saved`;
    const fuelBadge = document.getElementById('kpi-fuel-badge');
    if (fuelBadge) {
      fuelBadge.textContent = fuelPct >= 0 ? `-${fuelPct.toFixed(0)}%` : `+${Math.abs(fuelPct).toFixed(0)}%`;
    }

    document.getElementById('kpi-co2-kg').textContent = `${(co2AvoidedKg * 1000).toFixed(0)} g`;
    const co2Badge = document.getElementById('kpi-co2-badge');
    if (co2Badge) {
      co2Badge.textContent = co2Pct >= 0 ? `-${co2Pct.toFixed(0)}%` : `+${Math.abs(co2Pct).toFixed(0)}%`;
      co2Badge.className = co2Pct >= 0 ? 'font-mono tabular font-medium text-emerald-400' : 'font-mono tabular font-medium text-amber-400';
    }
    document.getElementById('kpi-sim-clock').textContent = `${formatSimClock(fixedWorld.simTime)} · ${fixedWorld.totalSpawned} veh`;

    const resEl = document.getElementById('sim-emergency-result');
    if (resEl && (adaptiveWorld.lastAmbulanceClearSec !== null || fixedWorld.lastAmbulanceClearSec !== null)) {
      const fTxt = fixedWorld.lastAmbulanceClearSec !== null ? `${fixedWorld.lastAmbulanceClearSec.toFixed(1)}s` : 'waiting...';
      const aTxt = adaptiveWorld.lastAmbulanceClearSec !== null ? `${adaptiveWorld.lastAmbulanceClearSec.toFixed(1)}s` : 'clearing...';
      let deltaTxt = '';
      if (fixedWorld.lastAmbulanceClearSec !== null && adaptiveWorld.lastAmbulanceClearSec !== null) {
        const diff = fixedWorld.lastAmbulanceClearSec - adaptiveWorld.lastAmbulanceClearSec;
        const pct = (diff / Math.max(0.1, fixedWorld.lastAmbulanceClearSec)) * 100;
        deltaTxt = diff > 0 ? `  (${diff.toFixed(1)}s / ${pct.toFixed(0)}% faster)` : '';
      }
      resEl.textContent = `Ambulance clearance — Fixed: ${fTxt} · Smart: ${aTxt}${deltaTxt}`;
      resEl.classList.remove('hidden');
    }

    document.getElementById('fixed-phase-pill').textContent = formatPhaseLabel(fixedWorld);
    document.getElementById('adaptive-phase-pill').textContent = formatPhaseLabel(adaptiveWorld);

    const fixedSub = document.getElementById('fixed-timing-readout');
    if (fixedSub) {
      fixedSub.textContent = `Static ${fixedWorld.fixedGreenSec}s Green · 3s Yellow · 1s All-Red`;
    }

    const formulaEl = document.getElementById('adaptive-formula-readout');
    const dotEl = document.getElementById('adaptive-status-dot');
    if (failSafeMode) {
      formulaEl.textContent = `Fail-Safe Active · Fixed ${adaptiveWorld.fixedGreenSec}s Cycle`;
      formulaEl.className = 'font-mono text-[11px] text-amber-400';
      dotEl.className = 'h-1.5 w-1.5 rounded-full bg-amber-400';
    } else if (adaptiveWorld.emergencyActive) {
      formulaEl.textContent = `Emergency Green Corridor (${adaptiveWorld.emergencyAxis})`;
      formulaEl.className = 'font-mono text-[11px] text-red-400 font-medium';
      dotEl.className = 'h-1.5 w-1.5 rounded-full bg-red-500';
    } else {
      formulaEl.textContent = 'Dynamic PCU-weighted signal timing (10s–60s)';
      formulaEl.className = 'font-mono text-[11px] text-[#8c93a0]';
      dotEl.className = 'h-1.5 w-1.5 rounded-full bg-emerald-500';
    }

    if ((waitChart || co2Chart) && fixedWorld.simTime - lastChartSampleSec >= 3.0) {
      lastChartSampleSec = fixedWorld.simTime;
      chartLabels.push(formatSimClock(fixedWorld.simTime));
      chartFixedWait.push(Number(fixedWait.toFixed(1)));
      chartAdaptiveWait.push(Number(adaptWait.toFixed(1)));
      chartFixedCo2.push(Number((co2FixedKg * 1000).toFixed(0)));
      chartAdaptiveCo2.push(Number((co2AdaptKg * 1000).toFixed(0)));
      if (chartLabels.length > 50) {
        chartLabels.shift();
        chartFixedWait.shift();
        chartAdaptiveWait.shift();
        chartFixedCo2.shift();
        chartAdaptiveCo2.shift();
      }
      if (waitChart) waitChart.update('none');
      if (co2Chart) co2Chart.update('none');
    }
  }

  function applyRatesToSliders() {
    DIRECTIONS.forEach((dir) => {
      const slider = document.getElementById(`slider-rate-${dir}`);
      const label = document.getElementById(`val-rate-${dir}`);
      if (slider) slider.value = String(ratesPerMin[dir]);
      if (label) label.textContent = String(ratesPerMin[dir]);
    });
  }

  DIRECTIONS.forEach((dir) => {
    const slider = document.getElementById(`slider-rate-${dir}`);
    const label = document.getElementById(`val-rate-${dir}`);
    if (!slider) return;
    slider.addEventListener('input', () => {
      ratesPerMin[dir] = Number(slider.value);
      label.textContent = slider.value;
      document.querySelectorAll('.preset-btn').forEach((b) => b.classList.remove('active'));
    });
  });

  const fixedTimerSelect = document.getElementById('select-fixed-green');
  if (fixedTimerSelect) {
    fixedTimerSelect.addEventListener('change', () => {
      const sec = Number(fixedTimerSelect.value) || 30;
      fixedWorld.fixedGreenSec = sec;
      adaptiveWorld.fixedGreenSec = sec;
      resetSimulation(seed);
    });
  }

  document.querySelectorAll('.preset-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const key = btn.dataset.preset;
      if (!SCENARIOS[key]) return;
      document.querySelectorAll('.preset-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      ratesPerMin = { ...SCENARIOS[key] };
      applyRatesToSliders();
      resetSimulation(seed);
    });
  });

  document.querySelectorAll('.speed-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      speedMultiplier = Number(btn.dataset.speed) || 1;
      document.querySelectorAll('.speed-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
    });
  });

  const toggleBtn = document.getElementById('btn-sim-toggle');
  toggleBtn.addEventListener('click', () => {
    paused = !paused;
    toggleBtn.textContent = paused ? 'Resume' : 'Pause';
  });

  document.getElementById('btn-sim-reset').addEventListener('click', () => {
    resetSimulation(seed);
  });

  document.getElementById('btn-emergency').addEventListener('click', () => {
    dispatchEmergencyAmbulance();
  });

  document.getElementById('toggle-failsafe').addEventListener('change', (ev) => {
    failSafeMode = Boolean(ev.target.checked);
  });

  let lastFrameMs = performance.now();
  function animate(nowMs) {
    const rawDt = Math.min(0.05, Math.max(0.001, (nowMs - lastFrameMs) / 1000.0));
    lastFrameMs = nowMs;

    const simVisible = !document.getElementById('tab-sim').classList.contains('hidden');
    if (!paused && simVisible) {
      const totalDt = rawDt * speedMultiplier;
      const steps = speedMultiplier > 2 ? 4 : speedMultiplier > 1 ? 2 : 1;
      const subDt = totalDt / steps;
      for (let s = 0; s < steps; s++) {
        generateSeededArrivals(subDt);
        fixedWorld.step(subDt, failSafeMode);
        adaptiveWorld.step(subDt, failSafeMode);
      }
    }

    if (simVisible) {
      const flashClock = nowMs / 1000.0;
      const fixedCtx = setupHiDpiCanvas(fixedCanvas);
      const adaptiveCtx = setupHiDpiCanvas(adaptiveCanvas);
      drawIntersection(fixedCtx, fixedWorld, flashClock);
      drawIntersection(adaptiveCtx, adaptiveWorld, flashClock);
      updateDashboardKPIs(nowMs);
    }

    requestAnimationFrame(animate);
  }

  window.NepalSimSync = function syncSimChartsToAnalytics() {
    lastKpiUpdate = 0;
    updateDashboardKPIs(performance.now());
    if (waitChart) {
      waitChart.resize();
      waitChart.update('none');
    }
    if (co2Chart) {
      co2Chart.resize();
      co2Chart.update('none');
    }
  };

  initLiveCharts();
  applyRatesToSliders();
  resetSimulation(seed);
  requestAnimationFrame(animate);
})();

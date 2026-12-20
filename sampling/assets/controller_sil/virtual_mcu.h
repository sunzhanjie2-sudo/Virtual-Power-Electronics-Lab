/* Peripheral time base in us. Fast events split a 100 us plant interval.
   One conversion frame may contain two parallel cores. Both register
   writes and timer zero edges are ordered, including coincident edges. */
#ifndef PCS_VIRTUAL_MCU_H
#define PCS_VIRTUAL_MCU_H
#define NEVER 1.e30
#define EPS_US 1.e-7
typedef struct {
    FILE *trace;
    double base, frame, next_i, next_v, next_irq, next_load;
    double actual_i, filtered_i, filtered_v, sample_i, sample_v, pin_i, pin_v;
    double feedback_v, code, last_v, cmp, cmd, last_power, peak, tripped_at;
    int started, valid, driving, pending, oc, error, number;
    /* start, i_true, i_pin, i_code, v_true, v_pin, v_code, ref, set_a,
       shadow, load_due, active_before, disposition, actuation_us, ISR finish */
    double row[15];
    double extra[21];
    int queued;
} VirtualMCU;

/* An AC or PV zero edge can occur later than the BDC edge. Each timer
   period fits inside one frame. Wait for the next ISR before serializing. */
static void write_row(VirtualMCU *m) {
    if(!m->queued)return;
    if(fwrite(m->row,sizeof(m->row),1,m->trace)!=1)m->error=1;
    if(d.active){
        if(fwrite(m->extra,sizeof(m->extra),1,m->trace)!=1 ||
           fwrite(d.loaded,sizeof(d.loaded),1,m->trace)!=1)m->error=1;
    }
    m->queued=0;
}
static void finish_row(VirtualMCU *m,int outcome,double t) {
    if(!m->pending) return;
    m->row[12]=outcome;
    m->row[13]=t;
    m->queued=1;
    if(!d.active)write_row(m);
    m->pending=0; m->next_load=NEVER;
}
static void mute_bridge(VirtualMCU *m) {
    if(d.active) gate_off(BDC);
    finish_row(m,3,-1);
    m->driving=0;
    m->cmd=0; m->cmp=-1;
}
static void reset_adc(VirtualMCU *m) {
    mute_bridge(m);
    m->started=0; m->code=-1; m->last_v=-NEVER; m->feedback_v=0;
    m->next_i=m->next_v=m->next_irq=m->next_load=NEVER;
}
static void schedule_frame(VirtualMCU *m,const Spec *p) {
    if(d.active)dsp_frame(m->frame);
    m->next_i=m->frame+p->i_capture;
    m->next_v=m->frame+p->capture_us;
    m->next_irq=m->frame+p->end_scan+p->irq_delay+p->isr_us;
}
static void start_adc(VirtualMCU *m,const Spec *p,double t) {
    clear_pwm();
    m->started=1; m->base=m->frame=t; m->number=0;
    schedule_frame(m,p);
}
static double counts(double value,double gain,double zero,const Spec *p) {
    return clamp(nearbyint((value*gain+zero)/p->lsb),0,p->maxcode);
}
static void dispatch(VirtualMCU *m,const Spec *p,double t,double v,int dc,
                     int adc,double ref,double load,double pv,int limited) {
    if(!m->started) return;
    /* Load old shadow first. A write exactly on the zero edge waits one period. */
    if(t+EPS_US>=m->next_load) {
        if(dc && !m->oc) {
            m->driving=1; m->cmp=m->row[9]; m->cmd=m->row[8];
            if(d.active)gate_load(BDC,m->cmp/p->top,t);
            finish_row(m,1,m->next_load);
        } else finish_row(m,3,-1);
    }
    if(t+EPS_US>=m->next_i) {
        m->sample_i=m->actual_i;
        m->pin_i=m->filtered_i;
        m->next_i=NEVER;
    }
    if(t+EPS_US>=m->next_v) {
        m->sample_v=v; m->pin_v=m->filtered_v; m->valid=adc;
        m->next_v=NEVER;
    }
    if(t+EPS_US<m->next_irq) return;
    if(d.active) {
        write_row(m);
        for(int j=0;j<3;j++)d.loaded[j]=-1.;
    }
    double i_code=counts(m->pin_i,p->i_gain,p->i_zero,p);
    double amps=(i_code*p->lsb-p->i_zero)/p->i_gain;
    double v_code=-1, compare=-1, cmd=0, due=-1;
    if(m->valid) {
        v_code=counts(m->pin_v,p->gain,p->offset,p);
        m->code=v_code; m->feedback_v=(v_code*p->lsb-p->offset)/p->gain;
        m->last_v=m->frame+p->capture_us;
    }
    int run=dc && m->valid && !m->oc;
    double raw=-1.,available=p->current_limit*(limited?.25:1.);
    if(d.active) {
        if(m->valid)d.held_v[VBUS]=m->pin_v*p->gain+p->offset;
        if(!d.main_stop)d.held_v[IBAT]=m->pin_i*p->i_gain+p->i_zero;
        raw=dsp_main_isr(p,t,m->feedback_v,amps,v_code,i_code,run,ref,load,pv,available,&cmd);
        dsp_trace_frame(m->extra);
        run=run && !d.pending && !d.main_stop && raw>=0.;
    } else if(run)raw=bdc_isr(p,m->feedback_v,amps,ref,load,pv,available,&cmd);
    if(run) {
        if(!isfinite(raw)||!isfinite(cmd)) {m->error=1;return;}
        compare=clamp(round(raw),0,p->top);
        double period=p->top/p->timer_mhz;
        due=m->base+(floor((m->next_irq-m->base+EPS_US)/period)+1)*period;
    }
    /* F5 requires at least one PWM update per sample frame. */
    if(m->pending) {m->error=1;return;}
    double row[]={m->frame,m->sample_i,m->pin_i,i_code,m->sample_v,m->pin_v,v_code,
                  ref,cmd,compare,due,m->cmp,0,-1,m->next_irq};
    for(int i=0;i<15;i++) m->row[i]=row[i];
    m->pending=1;
    if(run) m->next_load=due;
    else {
        finish_row(m,!m->valid?2:(d.active && d.main_stop?5:0),-1);
        if(!m->valid) mute_bridge(m);
        if(d.active && (!m->valid || (!d.main_stop && raw<0.))) {mute_bridge(m);dsp_mute_ac();}
    }
    m->frame=m->base+(++m->number)*p->sample_us;
    schedule_frame(m,p);
}

#include "network_bridge.h"

/* Transition samples are right-continuous. Record the current state at each
   plant boundary, including ADC acquisition, ISR, timer and gate events. */
static void sample_switch(VirtualMCU *m,const Spec *p,double t,double bus,int pre) {
    double vx=d.cap_v+d.rd*(d.bridge_i-d.grid_i);
    double ub=terminal_v(sw.ac.state,bus,d.bridge_i,vx);
    double pin=m->filtered_i*p->i_gain+p->i_zero;
    extrema(bus,m->actual_i,ub,pin);
    if(!sw.detail || t<sw.start-EPS_US || t>=sw.stop-EPS_US)return;
    if(sw.network && !port_row())sw.error=1;
    double vals[]={t,ub,d.bridge_i,d.grid_i,d.cap_v,sw.ac.state,bus,dsp_pin(IINV),
        d.adc[IINV].sample*d.adc[IINV].gain+d.adc[IINV].offset,
        d.main.frame?d.main.code[IINV]:-1.,d.main.value[IINV],d.applied[INV],
        m->actual_i,sw.amps[0],sw.amps[1],sw.amps[2],sw.amps[3],
        sw.leg[0].state,sw.leg[1].state,sw.leg[2].state,sw.leg[3].state,
        d.current[0],d.current[1],d.voltage[0],d.voltage[1],sw.solar[0].state,sw.solar[1].state,
        d.connected,d.pending,fabs(t-sw.capture_at)<EPS_US,
        d.line*sin(2*PI*p->grid_hz*t*1e-6+p->grid_shift*PI/180.),pin,
        m->filtered_v*p->gain+p->offset,m->code,m->feedback_v,m->cmp,
        pre?fmax(0.,(p->battery-bus)/p->rpre):0.,
        m->last_v<0.?-1.:t-m->last_v};
    if(fwrite(vals,sizeof(vals),1,sw.detail)!=1 ||
       !dsp_trace(sw.detail,t,p,pin,m->cmp,m->actual_i,bus))sw.error=1;
}

/* Each leg has its own interleaved switch pole. Sum the high-side work
   only while connected to the bus. The controller sees total current. */
static void integrate_mcu(VirtualMCU *m,const Spec *p,double begin,double *v,double *heat,
                          int pre,int dc,int adc,double reference,double load,double pv,int limited) {
    if(!dc) mute_bridge(m);
    const double end=begin+100.;
    double t=begin,energy=0;
    if(d.active)begin_record();
    while(t<end-EPS_US) {
        if(d.active) {
            dsp_dispatch(t);
            if(d.pending||m->oc){dc=0;mute_bridge(m);dsp_mute_ac();}
        }
        dispatch(m,p,t,*v,dc,adc,reference,load,pv,limited);
        if(d.active && d.pending){dc=0;mute_bridge(m);dsp_mute_ac();}
        if(m->error) return;
        double next=fmin(end, fmin(fmin(m->next_i,m->next_v),fmin(m->next_irq,m->next_load)));
        if(m->driving || m->actual_i!=0.) next=fmin(next,t+2.);
        if(d.active) {
            next=fmin(next,dsp_deadline(t));
            next=fmin(next,t+(dc || d.connected || d.bridge_i!=0.?2.:10.));
        }
        double duty=m->driving?(d.active?d.applied[BDC]:m->cmp/p->top):-1.;
        next=fmin(next,next_switch(p,t,m->base,duty));
        if(sw.network){
            next=fmin(next,t+maxstep*1e6);
            if(!network_boundary(m,p,t,v)){m->error=16;return;}
        }
        if(d.active)sample_switch(m,p,t,*v,pre);
        double dt=(next-t)*1.e-6;
        if(dt<=0) {m->error=1;return;}
        if(sw.network){
            if(!propagate_network(m,p,t,&next,v,heat,&energy,&load,&pv)){
                m->error=16;return;
            }
            t=next;
            continue;
        }
        double dc_power=0, prev_i=m->actual_i, prev_v=*v;
        if(duty>=0. || m->actual_i!=0. || sw.amps[0]!=0. || sw.amps[1]!=0. || sw.amps[2]!=0. || sw.amps[3]!=0.) {
            double i1=0.,raw=0.,l=p->inductance*sw.count,r=p->resistance*sw.count;
            for(int n=0;n<sw.count;n++){
                int state=sw.leg[n].state;
                double old=sw.amps[n];
                int diode=(state==BLANK || state==PWM_OFF);
                int high=(diode?old>0.:state==1);
                double e=p->battery-(high?*v:0.);
                double i=old+dt*(e-r*old)/(l+.5*dt*r);
                double fraction=1.;
                if(diode && old*i<=0.) {
                    fraction=old==0.?0.:old/(old-i);
                    i=0.;
                }
                sw.amps[n]=i;
                i1+=i;
                if(high)raw+=*v*.5*(old+i)*fraction;
            }
            dc_power=raw>=0?raw*p->eta_dc:raw/p->eta_chg;
            m->actual_i=i1;
            m->peak=fmax(m->peak,fabs(i1));
            if(duty>=0. && (i1>=p->trip_hi || i1<=p->trip_lo)) {
                m->oc=1;
                if(m->tripped_at<0) m->tripped_at=next;
                mute_bridge(m);
            }
        }
        if(d.active){
            double inverter=0,solar=0;
            dsp_step(p,*v,t,dt,&inverter,&solar);
            load=inverter;pv=solar;
        }
        double ip=pre?fmax(0,(p->battery-*v)/p->rpre):0.;
        double g=1/p->bleed,src=0;
        if(ip>0) {g+=1/p->rpre;src=p->battery/p->rpre;}
        double x=g*dt/p->capacitance, vinf=src/g;
        if(ip>0) {
            double a=p->battery-vinf,b=vinf-*v;
            *heat+=dt/p->rpre*(a*a+2*a*b*(-expm1(-x)/x)+b*b*(-expm1(-2*x)/(2*x)));
        }
        double relaxed=vinf+(*v-vinf)*exp(-x);
        *v=sqrt(fmax(0.,relaxed*relaxed+2*(dc_power+pv-load)*dt/p->capacitance));
        /* Positive from DC+ into Cdc. Includes all converter ports, precharge and bleed. */
        if(d.active)capacitor_step(p->capacitance*(*v-prev_v)/dt,dt);
        m->filtered_v=filter_ramp(m->filtered_v,prev_v,*v,dt,p->cutoff);
        m->filtered_i=filter_ramp(m->filtered_i,prev_i,m->actual_i,dt,p->i_cutoff);
        t=next;
        energy+=dt*dc_power;
    }
    if(d.active) {
        double vx=d.cap_v+d.rd*(d.bridge_i-d.grid_i);
        extrema(*v,m->actual_i,terminal_v(sw.ac.state,*v,d.bridge_i,vx),
                m->filtered_i*p->i_gain+p->i_zero);
        end_record();
    }
    m->last_power=energy/DT;
}
#endif

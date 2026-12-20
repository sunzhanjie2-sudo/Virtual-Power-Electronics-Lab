/* DC-coupled single phase plant. Tick k records x(k) before
   propagation to k+1. Only the supervisor is allowed to request contacts. */
#include <stdio.h>
#include <stdlib.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif
#include "pcs_sequence.h"

#define DT 0.0001
#define PI 3.141592653589793
enum { BAT_ON, BAT_OFF, START, STOP, RESET, BMS_FAIL, BMS_OK, AC_LOSS,
       AC_BACK, HW_TRIP, HW_CLEAR, PRE_OPEN, PRE_OK, BAT_OPEN, BAT_OK,
       GRID_OPEN, GRID_OK, GRID_WELD, UNWELD, AUX_LOSS, AUX_BACK, ADC_LOSS, ADC_BACK, DERATE, RESTORE,
       SUPPLY_ONLY, LEAK_ON, LEAK_OFF, CAN_LOST, CAN_OK, CPU_HALT, CPU_BACK,
       AUX_HALT, AUX_RESUME, SHADE, SUN, PV_DARK, PV_FULL };
typedef struct { int actual, last, due; } Relay;
typedef struct { int tick, kind; } Action;

static void contact(Relay *k,int cmd,int failed,int welded,int tick,int delay) {
    if (cmd!=k->last) { k->last=cmd; k->due=tick+delay; }
    if (welded && k->actual) return;
    if (failed) k->actual=0;
    else if (tick>=k->due) k->actual=cmd;
}
static double clamp(double x,double lo,double hi){return fmin(hi,fmax(x,lo));}
#include "dsp_model.h"
#include "virtual_mcu.h"
static double wrap(double x){return atan2(sin(x),cos(x));}
static int read_spec(Spec *p) {
#define GET(var) if(scanf("%lf",&p->var)!=1 || !isfinite(p->var)) return 0
    GET(battery); GET(target); GET(power); GET(capacitance); GET(rpre); GET(pre_pct); GET(pre_ms);
    GET(relay_ms); GET(ramp_ms); GET(boost_ms); GET(aux_ms); GET(bms_ms); GET(boot_ms); GET(bleed);
    GET(pv); GET(eta_pv); GET(eta_dc); GET(eta_chg); GET(current_limit); GET(grid_rms); GET(grid_hz);
    GET(gain); GET(offset); GET(lsb); GET(maxcode); GET(overvolt); GET(sample_us); GET(capture_us);
    GET(ready_us); GET(initial); GET(grid_shift); GET(ac_eff); GET(recovery_ms); GET(duration); GET(cutoff);
    GET(mcu);
    if(p->mcu) {
        GET(i_gain); GET(i_zero); GET(i_cutoff); GET(i_capture); GET(i_ready); GET(end_scan);
        GET(irq_delay); GET(isr_us); GET(timer_mhz); GET(top); GET(tau_i); GET(inductance);
        GET(resistance); GET(trip_hi); GET(trip_lo);
        if(!read_legs()) return 0;
        if(p->sample_us<5 || p->inductance<=0 || p->top<2 || p->timer_mhz<=0 ||
           p->top/p->timer_mhz>p->sample_us+EPS_US ||
           p->end_scan+p->irq_delay+p->isr_us>p->sample_us+EPS_US) return 0;
    }
#undef GET
    return p->duration>0 && p->duration<=12000 && p->capacitance>0 && p->sample_us>0;
}
int main(int argc, char **argv) {
    Spec spec,*p=&spec;
    Action events[96];
    int n,ev=0;
    if(!read_spec(p))return 2;
    int last=(int)round(p->duration*10);
    /* The built-in controller keeps its complete state here. A trial may
       request in-memory restart points (via its private temporary directory).
       Custom firmware can have globals of its own and always runs from zero. */
    int first=0, snapshot_stride=0;
    FILE *cache=NULL;
    if(p->mcu==2) {
#ifndef PCS_DSP_APPLICATION
        return 13;
#endif
        if(!read_dsp(p))return 10;
        d.aux_trace=fopen("aux.bin","wb");
        if(!d.aux_trace)return 7;
        sw.envelope=fopen("peaks.bin","wb");
        if(!sw.envelope)return 7;
        if(argc==2) {
            snapshot_stride=atoi(argv[1]);
            if(snapshot_stride<1)return 2;
            cache=fopen("cache.bin","wb");
            if(!cache)return 7;
        }
        if(argc==3 || argc==4) {
            int lo=atoi(argv[1]),hi=atoi(argv[2]);
            if(lo<0 || hi<=lo || hi>last || hi-lo>1000)return 2;
            if(argc==4){
                first=atoi(argv[3]);
                if(first<=0 || first>lo)return 2;
                cache=fopen("resume.bin","rb");
                if(!cache)return 7;
            }
            sw.start=lo*100.;sw.stop=hi*100.;
            last=hi;
            sw.detail=fopen("switch.bin","wb");
            if(!sw.detail)return 7;
        }
    }
    if(scanf("%d",&n)!=1 || n<0 || n>96) return 2;
    for(int i=0;i<n;i++)
        if(scanf("%d%d",&events[i].tick,&events[i].kind)!=2) return 3;
#ifdef _WIN32
    _setmode(_fileno(stdout),_O_BINARY);
#endif
    int coupled=0;
    if(p->mcu==2 && scanf("%d",&coupled)==1 && coupled && !read_network())return 15;
    Inputs u={0}; Control c={0};
    Relay pre={0},bat={0},grid={0};
    int bms=1,ac=1,aux=1,adc=1,fail_p=0,fail_b=0,fail_g=0,weld=0,limited=0;
    int stop=0,reset=0,online=-1,urgent=0,request=0,code=-1;
    int relay=(int)round(p->relay_ms*10);
    double vc=p->initial,rail=0,ej=0,pp=0,pa=0,theta=0,omega=0,measured=0;
    double last_sample=-1e9;
    double light=1.;
    static double sense[120001];
    sense[0]=vc;
    VirtualMCU m={0};
    if(p->mcu) {
        reset_adc(&m); m.tripped_at=-1; m.filtered_v=vc;
        m.trace=fopen("mcu.bin","wb");
        if(!m.trace) return 7;
    }
    for(int k=first;k<=last;k++) {
        if(cache && (first || k%snapshot_stride==0)){
            /* Before this tick's external events. Never transfer file handles.
               An identical host verifies resumed output against the full run. */
            FILE *mt=m.trace,*at=d.aux_trace;
            m.trace=d.aux_trace=NULL;
            int tick=k;
#define STATE_IO(v) do { if ((first ? fread(&(v),sizeof(v),1,cache) : \
                                     fwrite(&(v),sizeof(v),1,cache))!=1)return 14; } while(0)
            STATE_IO(tick); STATE_IO(ev); STATE_IO(u); STATE_IO(c);
            STATE_IO(pre); STATE_IO(bat); STATE_IO(grid);
            STATE_IO(bms); STATE_IO(ac); STATE_IO(aux); STATE_IO(adc);
            STATE_IO(fail_p); STATE_IO(fail_b); STATE_IO(fail_g); STATE_IO(weld); STATE_IO(limited);
            STATE_IO(stop); STATE_IO(reset); STATE_IO(online); STATE_IO(urgent); STATE_IO(request);
            STATE_IO(vc); STATE_IO(rail); STATE_IO(ej); STATE_IO(pp); STATE_IO(pa);
            STATE_IO(theta); STATE_IO(omega); STATE_IO(light);
            STATE_IO(m); STATE_IO(d); STATE_IO(sw.ac); STATE_IO(sw.solar);
            STATE_IO(sw.leg); STATE_IO(sw.amps); STATE_IO(sw.capture_at);
            if(sw.network){
                STATE_IO(linknet); STATE_IO(gate); STATE_IO(part);
                STATE_IO(previous); STATE_IO(amp); STATE_IO(guess); STATE_IO(x);
                STATE_IO(sw.terminal);
            }
#undef STATE_IO
            m.trace=mt;d.aux_trace=at;
            if(first) {
                if(tick!=first || ev<0 || ev>n)return 14;
                fclose(cache);cache=NULL;
            }
        }
        const double t=k*.1;
        while(ev<n && events[ev].tick==k) {
            switch(events[ev++].kind) {
            case BAT_ON:u.source=1;request=1;break;
            case SUPPLY_ONLY:u.source=1;request=0;break;
            case BAT_OFF:u.source=0;request=0;break;
            case START:if(c.state!=FAULT)request=1;break;
            case STOP:stop=1;request=0;break;
            case RESET:reset=1;break;
            case BMS_FAIL:bms=0;break; case BMS_OK:bms=1;break;
            case AC_LOSS:ac=0;break;case AC_BACK:ac=1;break;
            case HW_TRIP:u.trip=1;break;case HW_CLEAR:u.trip=0;break;
            case PRE_OPEN:fail_p=1;break;case PRE_OK:fail_p=0;break;
            case BAT_OPEN:fail_b=1;break;case BAT_OK:fail_b=0;break;
            case GRID_OPEN:fail_g=1;break;case GRID_OK:fail_g=0;break;
            case GRID_WELD:weld=1;break;case UNWELD:weld=0;break;
            case AUX_LOSS:aux=0;break;case AUX_BACK:aux=1;break;
            case ADC_LOSS:adc=0;break;case ADC_BACK:adc=1;break;
            case DERATE:limited=1;break;case RESTORE:limited=0;break;
            case LEAK_ON:d.leak=1;break;case LEAK_OFF:d.leak=0;break;
            case CAN_LOST:d.lost=1;d.tx_due=DSP_NA;break;case CAN_OK:d.lost=0;break;
            case CPU_HALT:d.main_stop=1;break;case CPU_BACK:d.main_stop=0;break;
            case AUX_HALT:d.aux_stop=1;break;case AUX_RESUME:d.aux_stop=0;break;
            case SHADE:d.sun=.5;break;case SUN:d.sun=1.;break;
            case PV_DARK:light=d.sun=0.;break;
            case PV_FULL:light=d.sun=1.;break;
            default:return 4;
            }
        }
        u.reset_n=rail>=(u.reset_n?2.85:3.10);
        if (!u.reset_n) { online=-1;code=-1;last_sample=-1e9;measured=0; }
        else if (online<0) online=k;
        u.bms_ok=bms && online>=0 && k-online>=(p->boot_ms+p->bms_ms)*10;
        u.ac_good=ac;
        /* Only the most recently completed conversion is visible to the slow task.
           Interpolate the analog trace at the F7 capture instant, not at readout. */
        if(p->mcu) {
            if(online<0) reset_adc(&m);
            else if(!m.started && k-online>=p->boot_ms*10) start_adc(&m,p,k*100.);
            code=(int)m.code; measured=m.feedback_v;
            last_sample=m.last_v-online*100.;
        } else if (online>=0 && adc) {
            double us=(k-online)*100.,j=floor((us-p->ready_us+1.e-7)/p->sample_us);
            double sample=j*p->sample_us+p->capture_us;
            if (j>=0 && sample>last_sample) {
                last_sample=sample;
                double x=clamp(online+sample/100.,0.,k);
                int lo=(int)floor(x), hi=lo<k?lo+1:k;
                double pin=sense[lo]+(sense[hi]-sense[lo])*(x-lo);
                code=(int)clamp(nearbyint((pin*p->gain+p->offset)/p->lsb),0,p->maxcode);
                measured=(code*p->lsb-p->offset)/p->gain;
            }
        }
        u.fresh=code>=0 && (k-online)*100.-last_sample<=fmax(3000.,2*p->sample_us);
        if(d.active){
            dsp_power(k*100.,online,m.started);
            dsp_dispatch(k*100.);
            d.line=ac?1.41421356237*p->grid_rms:0.;
            d.phase=theta;
        }
        u.bus=measured;
        u.kp=pre.actual;u.kb=bat.actual;u.kg=grid.actual;
        /* Ideal orthogonal grid source and second-order phase tracker. */
        double phase=2*PI*p->grid_hz*k*DT+p->grid_shift*PI/180.;
        u.phase_error=wrap(phase-theta);
        /* Snapshot requests before the 1 ms task consumes them. Feedback is read
           before the plant moves the contacts, not after the command is issued. */
        int inputs=request+2*stop+4*reset;
        int sampled_contacts=u.kp+2*u.kb+4*u.kg;
        if (u.trip && c.state>=CHECK)urgent=1;
        if (k%10==0) {
            u.start=request;u.stop=stop;u.clear=reset;
            if(m.oc && c.state!=FAULT) latch(&c,CURRENT_TRIP,k/10);
            else if (urgent && c.state!=FAULT) latch(&c,EXTERNAL_TRIP,k/10);
            else if(d.active && d.pending && c.state!=FAULT) latch(&c,(Reason)d.pending,k/10);
            else {
                Inputs cpu=u;
                if(d.active){
                    int permit=dsp_link(k*100.) && d.main.can_value && !d.aux_fault &&
                               !dsp_watch(k*100.) && !d.main_fault;
                    if(!permit) {cpu.start=0;cpu.trip=(c.state==FAULT)||u.trip;}
                }
                supervise(&c,&cpu,p,k/10);
                if(c.state==STANDBY && !c.reason)d.pending=0;
            }
            if(c.state==FAULT) m.oc=0;
            reset=stop=0;
            if (!u.trip) urgent=0;
            if (c.state==FAULT || c.state==PRE || c.state==STOPPING) request=0;
        }
        int live=u.source && u.reset_n && !urgent && !u.trip && !m.oc && !d.pending;
        int command=(c.cmd_p+2*c.cmd_b+4*c.cmd_g)*(live?1:0);
        contact(&pre,command&1,fail_p,0,k,relay);
        contact(&bat,(command>>1)&1,fail_b,0,k,relay);
        contact(&grid,(command>>2)&1,fail_g,weld,k,relay);
        int dc=live && c.enable_dc && bat.actual && (!d.active || m.valid);
        int gate=dc && c.enable_ac && grid.actual && ac;
        if(d.active){
            d.connected=grid.actual && ac;
            if(!d.connected)d.grid_i=0.;
            d.gate=gate;
            d.main.demand_w=c.demand;
            d.main.ramp=fabs(p->power)>1?fabs(c.demand/p->power):0.;
            if(!gate)dsp_mute_ac();
        }
        if(!gate) {if(!d.active)pa=0;pp=0;}
        double ip=pre.actual && u.source ? fmax(0.,(p->battery-vc)/p->rpre) : 0.;
        double load=pa>=0?pa/p->ac_eff:pa*p->ac_eff;
        double support=0,ibat=ip;
        if(p->mcu) {
            if(!dc) mute_bridge(&m);
            /* A blocked pole can still carry diode current until extinction.
               Opening Kbat is an ideal disconnect without an arc model. */
            if(!bat.actual || !u.source) {
                m.actual_i=0.;
                for(int n=0;n<sw.count;n++)sw.amps[n]=0.;
            }
            support=m.last_power;
            ibat+=m.actual_i;
        } else if (dc) {
            /* Average BDC port with current limit; energy feedforward and voltage feedback. */
            double target=load-pp+vc*vc/p->bleed + (c.reference-measured)*p->capacitance*fmax(vc,1.)/.008;
            double available=p->battery*p->current_limit*(limited?.25:1.);
            support=clamp(target,-available/p->eta_chg,available*p->eta_dc);
            ibat+=(support>0?support/p->eta_dc:support*p->eta_chg)/p->battery;
        }
        if(sw.network){
            linknet.battery=bat.actual && u.source;
            linknet.pre_on=pre.actual && u.source;
            next_switch(p,k*100.,m.base,m.driving?d.applied[BDC]:-1.);
            if(!network_boundary(&m,p,k*100.,&vc))return 16;
            ip=amp[linknet.pre];
            ibat=ip+m.actual_i;
            if(!sw.detail && !port_row())return 9;
        }
        int env=u.source+2*u.reset_n+4*u.bms_ok+8*ac+16*u.trip+32*u.fresh+64*dc+128*gate+256*limited;
        /* The analog pin is the continuous front-end model at this instant.
           The code can still hold a much older sample, even after ADC loss. */
        double pin_v=(p->mcu?m.filtered_v:sense[k])*p->gain+p->offset;
        double age_us=code<0?-1:fmax(0.,(k-online)*100.-last_sample);
        double samples[]={t,c.state,c.reason,rail,vc,measured,code,ip,ej,ibat,pa,pp,
            command,pre.actual+2*bat.actual+4*grid.actual,env,c.demand,u.phase_error*180/PI,
            c.reference,ac?p->grid_rms:0.,support,c.stable,
            pin_v,age_us,c.enable_dc,c.enable_ac,inputs,sampled_contacts,
            p->mcu && dc && m.driving?m.cmp:-1};
        if (fwrite(samples,sizeof(samples),1,stdout)!=1) return 5;
        if(d.active)next_switch(p,k*100.,m.base,m.driving?d.applied[BDC]:-1.);
        if(d.active && !dsp_trace(stdout,k*100.,p,m.filtered_i*p->i_gain+p->i_zero,samples[27],m.actual_i,vc))return 5;
        if (!isfinite(vc)||!isfinite(ibat)||!isfinite(ej)) return 6;

        if(p->mcu) {
            if(k==last) break;
            integrate_mcu(&m,p,k*100.,&vc,&ej,pre.actual && u.source,dc,adc,c.reference,load,pp,limited);
            if(m.error) return m.error==16?16:8;
        } else {
        /* Energy in the precharge resistor integrated over each exponential interval. */
        double g=1/p->bleed,src=0;
        if (ip>0.) {g+=1/p->rpre;src=p->battery/p->rpre;}
        double x=g*DT/p->capacitance, vinf=src/g;
        if (ip>0.) {
            double a=p->battery-vinf,b=vinf-vc;
            ej+=DT/p->rpre*(a*a+2*a*b*(-expm1(-x)/x)+b*b*(-expm1(-2*x)/(2*x)));
        }
        double relaxed=vinf+(vc-vinf)*exp(-x);
        vc=sqrt(fmax(0.,relaxed*relaxed+2*(support+pp-load)*DT/p->capacitance));
        if(k<120000) sense[k+1]=sense[k]+(vc-sense[k])*(-expm1(-DT*2*PI*p->cutoff));
        }
        rail+=((aux&&u.source?3.3:0.)-rail)*(-expm1(-.1/(aux&&u.source?p->aux_ms:2.)));
        if(d.active) {
            dsp_power_average(p,k,&pa,&pp);
            if(d.error)return 11;
        } else if (gate) {
            pa+=(c.demand-pa)*(-expm1(-DT/.003));
            double ratio=fabs(p->power)>1?fabs(c.demand/p->power):0.;
            pp+=(light*p->pv*p->eta_pv*ratio-pp)*(-expm1(-DT/.005));
        }
        if (u.reset_n && ac) {
            omega=clamp(omega+DT*10000*sin(u.phase_error),-50,50);
            theta=wrap(theta+DT*(2*PI*(p->grid_hz<55?50:60)+omega+141.42*sin(u.phase_error)));
        } else {theta=omega=0;}
    }
    if(p->mcu) {
        finish_row(&m,4,-1);
        write_row(&m);
        double tail[]={m.peak,m.tripped_at};
        if(m.error || fwrite(tail,sizeof(double),2,m.trace)!=2 || fclose(m.trace)!=0) return 9;
    }
    if(d.active && fclose(d.aux_trace)!=0)return 9;
    if(cache && fclose(cache)!=0)return 9;
    if(sw.envelope && fclose(sw.envelope)!=0)return 9;
    if(sw.detail && fclose(sw.detail)!=0)return 9;
    if(sw.network && !close_network())return 9;
    if(sw.error)return 9;
    return 0;
}

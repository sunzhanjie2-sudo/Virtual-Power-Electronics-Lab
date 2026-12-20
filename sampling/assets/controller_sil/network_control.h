/* Called once at the start of each carrier cycle, before switching edges.
   pwm->name is the high gate name. dt in s, measured and reference in V or A.
   Each driver owns mem[8]. Never include paths or code in a network JSON. */
static double controller_update(Driver *pwm, const Readings *io, double command) {
    if (!pwm->sense) return command;
    double error = pwm->target - pwm->measured;
    double change = pwm->ki * pwm->period * error;
    double trial = command + pwm->kp * error + pwm->mem[0] + change;
    if ((trial <= pwm->upper || change < 0.) && (trial >= pwm->lower || change > 0.))
        pwm->mem[0] += change;
    return command + pwm->kp * error + pwm->mem[0];
}
